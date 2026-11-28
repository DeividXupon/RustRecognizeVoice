"""Exercise forecast and routing contracts with synthetic weather data."""

import unittest


class WeatherPipelineTests(unittest.TestCase):
    def test_weather_events_reach_dashboard_without_research_audio_and_keep_final_answer(
        self,
    ) -> None:
        """Given an active spoken forecast,
        When weather progress and final text arrive,
        Then the dashboard shows them and no web-research sound plays.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_weather.py#L169-L199
        """
        from xupon.voice_interaction.turns.pipeline import (
            ResponseRuntime,
            Turn,
            Metrics,
        )
        from tests.support.turns import Answers, FakeHost, Voice, wait_until

        for fail in (False, True):
            with self.subTest(fail=fail):

                class WeatherAnswers(Answers):
                    supports_response_intent = True

                    async def stream(self, text, history, on_intent=None):
                        on_intent("tool")
                        yield dict(
                            event="weather", phase="searching", message="Consultando…"
                        )
                        yield dict(
                            event="weather",
                            phase="error" if fail else "done",
                            message="Falha na consulta" if fail else "",
                            data=None if fail else {"location": "São Paulo"},
                        )
                        yield (
                            "Não consegui consultar."
                            if fail
                            else "São Paulo está com 24 graus."
                        )

                events = []
                runtime = ResponseRuntime(
                    FakeHost(),
                    WeatherAnswers(),
                    Voice(),
                    None,
                    lambda event, **fields: events.append(dict(event=event, **fields)),
                )
                turn = Turn(4, "Como está o tempo?", [], Metrics(4, "/dev/null"))
                try:
                    runtime.start(turn)
                    self.assertTrue(
                        wait_until(
                            lambda: any(
                                e["event"] == "_response_complete" for e in events
                            )
                        )
                    )
                    weather = [e for e in events if e["event"] == "weather"]
                    self.assertEqual([e["id"] for e in weather], [4, 4])
                    self.assertEqual(weather[-1]["phase"], "error" if fail else "done")
                    self.assertFalse(turn.research_started.is_set())
                    self.assertFalse(turn.research_found.is_set())
                    self.assertFalse(any(e["event"] == "research" for e in events))
                    self.assertTrue(
                        any(
                            e["event"] == "answer" and e["phase"] == "done"
                            for e in events
                        )
                    )
                    complete = next(
                        e for e in events if e["event"] == "_response_complete"
                    )
                    self.assertEqual(
                        complete["farewell_kind"], None if fail else "answered"
                    )
                finally:
                    runtime.close()
