
    async def _run_loop(self) -> None:
        backoff = 2.0
        max_backoff = 60.0
        last_message_utc: Optional[datetime] = None

        while not self._stop_event.is_set():
            self._resubscribe_event.clear()

            connected_at = None
            resubscribe = False
            upstream_error = None

            self._store.set_stream_status(
                StreamStatus(
                    state="connecting",
                    available=False,
                    message="Connecting to live AISstream vessel feed...",
                    last_message_utc=last_message_utc,
                )
            )

            try:
                async with websockets.connect(
                    self._settings.aisstream_ws_url,
                    open_timeout=15,
                    ping_interval=20,
                    ping_timeout=20,
                    close_timeout=5,
                    max_size=2**22,
                ) as ws:
                    connected_at = asyncio.get_running_loop().time()

                    payload = self._build_subscription_payload()

                    await ws.send(json.dumps(payload))

                    logger.info(
                        "AISstream WebSocket connected; subscription sent "
                        "(mode=%s, boxes=%d)",
                        self._settings.aisstream_subscription_mode,
                        len(payload["BoundingBoxes"]),
                    )

                    self._store.set_stream_status(
                        StreamStatus(
                            state="connecting",
                            available=False,
                            message=(
                                "AISstream connected; waiting for vessel "
                                "position reports..."
                            ),
                            last_message_utc=last_message_utc,
                        )
                    )

                    while not self._stop_event.is_set():
                        if self._resubscribe_event.is_set():
                            await asyncio.sleep(0.6)
                            self._resubscribe_event.clear()

                            logger.info(
                                "Watched areas changed; reconnecting "
                                "to refresh AIS subscription"
                            )

                            resubscribe = True
                            break

                        try:
                            raw_msg = await asyncio.wait_for(
                                ws.recv(),
                                timeout=15.0,
                            )
                        except asyncio.TimeoutError:
                            # AIS can be quiet when few vessels are nearby.
                            # Keep the connection alive and let websocket
                            # ping/pong detect a dead connection.
                            continue

                        if isinstance(raw_msg, bytes):
                            raw_msg = raw_msg.decode(
                                "utf-8",
                                errors="replace",
                            )

                        try:
                            envelope = json.loads(raw_msg)
                        except json.JSONDecodeError:
                            logger.warning(
                                "Ignoring invalid JSON received from AISstream"
                            )
                            continue

                        if not isinstance(envelope, dict):
                            continue

                        report, static, err = parse_aisstream_envelope(
                            envelope
                        )

                        if err:
                            upstream_error = err
                            logger.error(
                                "AISstream returned an error frame: %s",
                                err,
                            )

                            self._store.set_stream_status(
                                StreamStatus(
                                    state="unavailable",
                                    available=False,
                                    message=(
                                        "AISstream rejected the subscription: "
                                        f"{err}"
                                    ),
                                    last_message_utc=last_message_utc,
                                )
                            )

                            await ws.close()
                            break

                        now_utc = datetime.now(timezone.utc)

                        if static is not None:
                            self._store.update_static_info(
                                mmsi=static["mmsi"],
                                ship_name=static.get("ship_name"),
                                ship_type=static.get("ship_type"),
                                destination=static.get("destination"),
                            )

                        if report is not None:
                            if self._store.upsert_vessel(report):
                                last_message_utc = now_utc

                                self._store.set_stream_status(
                                    StreamStatus(
                                        state="live",
                                        available=True,
                                        message=(
                                            "Receiving live vessel "
                                            "positions from AISstream."
                                        ),
                                        last_message_utc=last_message_utc,
                                    )
                                )

            except asyncio.CancelledError:
                break

            except Exception as exc:
                logger.warning(
                    "AISstream connection failed (%s): %s",
                    type(exc).__name__,
                    exc,
                )

                self._store.set_stream_status(
                    StreamStatus(
                        state="unavailable",
                        available=False,
                        message=(
                            "AISstream connection lost: "
                            f"{type(exc).__name__}: {exc}"
                        ),
                        last_message_utc=last_message_utc,
                    )
                )

            if self._stop_event.is_set():
                break

            # A requested subscription refresh should reconnect immediately.
            if resubscribe:
                continue

            # Reset backoff only after a stable connection.
            if connected_at is not None:
                uptime = (
                    asyncio.get_running_loop().time() - connected_at
                )
                if uptime >= 60:
                    backoff = 2.0

            delay = backoff
            backoff = min(backoff * 2.0, max_backoff)

            if upstream_error:
                logger.warning(
                    "AISstream subscription error; retrying in %.1f seconds",
                    delay,
                )
            else:
                logger.info(
                    "AISstream reconnecting in %.1f seconds",
                    delay,
                )

            await asyncio.sleep(delay)
