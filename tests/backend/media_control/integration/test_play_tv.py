"""Behavior tests for play tv."""

import base64
import json
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from xupon.conversation.ports import AnswerError
from xupon.adapters.media_control.opencode.client import OpenCodePlayTV
from xupon.features.media_control.service import (
    PlayTVError,
    load_config,
    run_job,
    save_json,
    windows_action,
    fingerprint,
    read_skill,
)
from tests.support.tool_stream import backend, connection, event, tool_call
from tests.support.reply_playback import RuntimeFixture
from tests.support.turns import gate, wait_until


class PlayRoutingTests(unittest.IsolatedAsyncioTestCase):
    def play(self, **fields):
        return SimpleNamespace(
            execute=AsyncMock(
                return_value=dict(
                    status="already_running", message="Jogo preservado.", **fields
                )
            ),
            aclose=AsyncMock(),
        )

    async def test_play_uses_only_game_enum_and_context_not_research_or_history(
        self,
    ) -> None:
        """Given a router with an available game tool,
        When a play request is routed,
        Then only the game enum and relevant context reach selection.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_play_tv.py#L23-L37
        """
        research, play = backend(), self.play()
        call = {
            "functionCall": {
                "name": "play_tv",
                "args": {"jogo": "majora", "destino": "tv"},
                "id": "call-1",
            },
            "thoughtSignature": "signature",
        }
        async with connection(
            [event([call]), event([{"text": "O jogo já está aberto."}])], research
        ) as (api, requests, _):
            api.play_tv = play
            result = [
                x
                async for x in api.stream(
                    "Abre esse na TV.",
                    [{"role": "user", "text": "Quero Majora. Informação privada."}],
                    conversation_id="a" * 32,
                )
            ]
        play.execute.assert_awaited_once_with(
            "majora", destination="tv", conversation_id="a" * 32
        )
        research.search.assert_not_awaited()
        self.assertEqual(result[0]["tool"], "play_tv")
        self.assertEqual(result[1]["phase"], "done")
        self.assertEqual(requests[1]["contents"][-2]["parts"], [call])
        response = requests[1]["contents"][-1]["parts"][0]["functionResponse"]
        self.assertEqual(response["id"], "call-1")
        self.assertEqual(response["response"]["status"], "already_running")
        self.assertEqual(
            requests[1]["toolConfig"]["functionCallingConfig"]["mode"], "ANY"
        )

    async def test_direct_or_ambiguous_answers_execute_nothing(self) -> None:
        """Given a router with an available game tool,
        When the result is direct chat or ambiguous,
        Then no launch occurs.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_play_tv.py#L39-L47
        """
        for text in (
            "Qual Zelda você quer abrir?",
            "Moonlight é um cliente de streaming.",
        ):
            research, play = backend(), self.play()
            async with connection([event([{"text": text}])], research) as (
                api,
                requests,
                _,
            ):
                api.play_tv = play
                self.assertEqual([x async for x in api.stream("Pedido")], [text])
            research.search.assert_not_awaited()
            play.execute.assert_not_awaited()
            self.assertEqual(len(requests), 1)

    async def test_web_route_cannot_execute_play(self) -> None:
        """Given a router with an available game tool,
        When the router chooses web research,
        Then no play command can execute.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_play_tv.py#L49-L56
        """
        research, play = backend(), self.play()
        async with connection(
            [event([tool_call("Novidades Zelda")]), event([{"text": "Notícias."}])],
            research,
        ) as (api, _, _):
            api.play_tv = play
            result = [x async for x in api.stream("Pesquisa novidades Zelda")]
        play.execute.assert_not_awaited()
        research.search.assert_awaited_once()
        self.assertNotIn("play_tv", str(result))

    async def test_invalid_or_multiple_actions_never_run(self) -> None:
        """Given a router with an available game tool,
        When the selection contains multiple actions or invalid arguments,
        Then no action runs.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_play_tv.py#L58-L72
        """
        for args in (
            {"jogo": "zelda"},
            {"jogo": "majora", "comando": "anything"},
            {"jogo": []},
        ):
            research, play = backend(), self.play()
            async with connection(
                [event([{"functionCall": {"name": "play_tv", "args": args}}])], research
            ) as (api, _, _):
                api.play_tv = play
                with self.assertRaises(AnswerError):
                    _ = [x async for x in api.stream("Pedido")]
            play.execute.assert_not_awaited()
        play = self.play()
        calls = [
            {
                "functionCall": {
                    "name": "play_tv",
                    "args": {"jogo": "majora", "destino": "tv"},
                }
            },
            tool_call(),
        ]
        async with connection([event(calls), event(calls)], backend()) as (api, _, _):
            api.play_tv = play
            with self.assertRaises(AnswerError):
                _ = [x async for x in api.stream("Pedido")]
        play.execute.assert_not_awaited()

    async def test_failure_reports_action_error_without_research_fallback(self) -> None:
        """Given a router with an available game tool,
        When media control fails,
        Then the action error is reported without research fallback.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_play_tv.py#L74-L83
        """
        play = self.play()
        play.execute.side_effect = PlayTVError("Outro jogo está aberto.")
        call = {
            "functionCall": {
                "name": "play_tv",
                "args": {"jogo": "majora", "destino": "tv"},
            }
        }
        async with connection(
            [event([call]), event([{"text": "Salve e feche o jogo atual primeiro."}])],
            backend(),
        ) as (api, _, _):
            api.play_tv = play
            result = [x async for x in api.stream("Pedido")]
        self.assertEqual(result[1]["phase"], "error")
        self.assertEqual(result[1]["tool"], "play_tv")
        self.assertIn("jogo atual", result[-1])

    async def test_play_available_with_research_disabled(self) -> None:
        """Given a router with an available game tool,
        When research is disabled,
        Then game control can still be selected.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_play_tv.py#L85-L91
        """
        play = self.play()
        call = {
            "functionCall": {
                "name": "play_tv",
                "args": {"jogo": "majora", "destino": "tv"},
            }
        }
        async with connection([event([call]), event([{"text": "Pronto."}])], None) as (
            api,
            requests,
            _,
        ):
            api.play_tv = play
            _ = [x async for x in api.stream("Pedido")]
        self.assertEqual(
            [d["name"] for d in requests[0]["tools"][0]["functionDeclarations"]],
            ["play_tv", "consultar_clima", "calendario", "responder_ao_usuario"],
        )


class PlayBridgeTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "job.json"
        config = load_config()
        skill = Path(self.folder.name) / "SKILL.md"
        skill.write_text(
            "---\nname: play-tv\n---\nUse Zelda64Recompiled para Majora; preserve os saves.\n"
        )
        config.update(enabled=True, skill_file=str(skill))
        save_json(
            self.path,
            dict(
                state="pending",
                game="majora",
                config=config,
                mode="launch",
                destination="tv",
                fingerprint=fingerprint(config, read_skill(config)),
            ),
        )

    def test_duplicate_command_launches_once_and_returns_same_evidence(self) -> None:
        """Given a disposable media-control job journal,
        When the same launch command arrives twice,
        Then the bridge executes once and returns the original evidence.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_play_tv.py#L105-L110
        """
        with patch(
            "xupon.features.media_control.service.windows_action",
            return_value={"status": "started", "game": "majora"},
        ) as run:
            first = run_job(self.path)
            self.assertEqual(first, run_job(self.path))
            run.assert_called_once()
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_invalid_result_in_journal_does_not_replay_a_completed_action(self) -> None:
        """Given a disposable media-control job journal,
        When a completed journal record has invalid evidence,
        Then the action is not replayed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_play_tv.py#L112-L118
        """
        for invalid in (
            "started",
            {},
            {"game": "another", "status": "started"},
            {"game": "majora", "status": "bad"},
        ):
            with self.subTest(result=invalid):
                save_json(self.path, dict(state="done", game="majora", result=invalid))
                with patch(
                    "xupon.features.media_control.service.windows_action"
                ) as run:
                    self.assertEqual(run_job(self.path)["status"], "error")
                    run.assert_not_called()

    def test_project64_is_blocked_before_any_windows_process_even_with_old_config(
        self,
    ) -> None:
        """Given a disposable media-control job journal,
        When an old configuration requests an unsupported emulator,
        Then launch is blocked before any Windows process starts.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_play_tv.py#L120-L125
        """
        config = load_config()
        config["games"]["majora"]["executable"] = (
            r"C:\Program Files (x86)\Project64 3.0\Project64.exe"
        )
        with (
            patch("xupon.features.media_control.service.subprocess.run") as run,
            self.assertRaises(PlayTVError),
        ):
            windows_action(config, "majora", destination="tv")
        run.assert_not_called()

    def test_legacy_job_without_version_cannot_execute(self) -> None:
        """Given a disposable media-control job journal,
        When the job lacks its version,
        Then it cannot execute.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_play_tv.py#L127-L133
        """
        job = json.loads(self.path.read_text())
        job.pop("fingerprint")
        save_json(self.path, job)
        with patch("xupon.features.media_control.service.windows_action") as run:
            self.assertEqual(run_job(self.path)["status"], "error")
        run.assert_not_called()

    def test_skill_edit_after_request_cancels_pending_launch(self) -> None:
        """Given a disposable media-control job journal,
        When the skill changes after a job is prepared,
        Then the pending launch is cancelled.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_play_tv.py#L135-L147
        """
        skill = self.path.parent / "SKILL.md"
        skill.write_text("---\nname: play-tv\n---\nVersão antiga")
        job = json.loads(self.path.read_text())
        job["config"]["skill_file"] = str(skill)
        job["fingerprint"] = fingerprint(job["config"], read_skill(job["config"]))
        save_json(self.path, job)
        skill.write_text("---\nname: play-tv\n---\nNão abra nenhum jogo agora.")
        with patch("xupon.features.media_control.service.windows_action") as run:
            result = run_job(self.path)
        self.assertEqual(result["status"], "error")
        self.assertIn("mudou", result["message"])
        run.assert_not_called()

    def test_destination_required_and_pc_is_forwarded_without_assuming_tv(self) -> None:
        """Given a disposable media-control job journal,
        When the request specifies a PC destination or omits it,
        Then the PC choice is forwarded and a missing destination is never assumed to be TV.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_play_tv.py#L149-L157
        """
        with (
            patch("xupon.features.media_control.service.subprocess.run") as run,
            self.assertRaises(PlayTVError),
        ):
            windows_action(load_config(), "majora")
        run.assert_not_called()
        with (
            patch(
                "xupon.features.media_control.service.shutil.which",
                return_value="powershell.exe",
            ),
            patch("xupon.features.media_control.service.subprocess.run") as run,
        ):
            run.return_value = SimpleNamespace(
                returncode=0, stdout=b'{"game":"majora","status":"started"}'
            )
            windows_action(load_config(), "majora", destination="pc")
        script = base64.b64decode(run.call_args.args[0][-1]).decode("utf-16-le")
        self.assertIn("$c.destination -eq 'tv' -and !$sun.Count", script)

    def test_majora_config_uses_recompiled_working_directory_without_old_rom(
        self,
    ) -> None:
        """Given a disposable media-control job journal,
        When the configured Majora game is prepared,
        Then the recompiled game's directory is used without the old ROM.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_play_tv.py#L159-L164
        """
        game = load_config()["games"]["majora"]
        self.assertTrue(game["executable"].endswith("Zelda64Recompiled.exe"))
        self.assertEqual(
            game["working_directory"], game["executable"].rsplit("\\", 1)[0]
        )
        self.assertEqual(game["arguments"], [])
        self.assertNotIn("Project64", json.dumps(game))

    def test_cancelled_or_incomplete_job_is_not_repeated(self) -> None:
        """Given a disposable media-control job journal,
        When an incomplete or cancelled job is revisited,
        Then the bridge does not repeat its action.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_play_tv.py#L166-L171
        """
        for state in ("cancelled", "running"):
            save_json(self.path, dict(state=state, game="majora"))
            with patch("xupon.features.media_control.service.windows_action") as run:
                self.assertEqual(run_job(self.path)["status"], "error")
                run.assert_not_called()

    def test_timeout_is_recorded_and_never_retries(self) -> None:
        """Given a disposable media-control job journal,
        When the helper times out,
        Then the result is journaled and no retry occurs.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_play_tv.py#L173-L177
        """
        with patch(
            "xupon.features.media_control.service.windows_action",
            side_effect=PlayTVError("Confira o PC."),
        ) as run:
            self.assertEqual(run_job(self.path)["status"], "error")
            self.assertEqual(run_job(self.path)["status"], "error")
            run.assert_called_once()

    def test_pending_job_cancelled_before_helper_starts(self) -> None:
        """Given a disposable media-control job journal,
        When a queued job is cancelled before the helper starts,
        Then the launch never executes.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_play_tv.py#L179-L183
        """
        OpenCodePlayTV._cancel_pending(self.path)
        with patch("xupon.features.media_control.service.windows_action") as run:
            self.assertEqual(run_job(self.path)["status"], "error")
            run.assert_not_called()

    def test_windows_receives_data_without_shell_interpolation_and_check_mode(
        self,
    ) -> None:
        """Given a disposable media-control job journal,
        When Windows receives arguments including special characters,
        Then the arguments stay data and check-only mode is preserved.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_play_tv.py#L185-L193
        """
        with (
            patch(
                "xupon.features.media_control.service.shutil.which",
                return_value="powershell.exe",
            ),
            patch("xupon.features.media_control.service.subprocess.run") as run,
        ):
            run.return_value = SimpleNamespace(
                returncode=0, stdout=b'{"game":"majora","status":"checked"}'
            )
            result = windows_action(load_config(), "majora", "check")
        self.assertEqual(result["status"], "checked")
        self.assertNotIn("shell", run.call_args.kwargs)
        script = base64.b64decode(run.call_args.args[0][-1]).decode("utf-16-le")
        self.assertIn("XuponPlayTV", script)
        self.assertNotIn("Stop-Process", script)


class PlayAudioTests(unittest.TestCase):
    def test_play_does_not_trigger_research_presets_or_found_sound(self) -> None:
        """Given a voice turn launching a game,
        When the media tool reports progress,
        Then neither research presets nor the source-found sound play.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_play_tv.py#L197-L222
        """
        harness = RuntimeFixture()
        harness.setUp()
        release = threading.Event()

        class Answers:
            async def stream(self, text, history=()):
                yield dict(
                    event="research", tool="play_tv", phase="searching", query="majora"
                )
                await gate(release)
                yield dict(
                    event="research",
                    tool="play_tv",
                    phase="done",
                    message="Jogo aberto.",
                )
                yield "Pronto."

            async def aclose(self):
                pass

        try:
            runtime, host, _, _ = harness.create(
                answers=Answers(), bank=harness.bank(research=True)
            )
            turn = harness.turn()
            runtime.start(turn)
            self.assertTrue(wait_until(lambda: "preset_drained" in turn.metrics.marks))
            self.assertFalse(turn.research_started.is_set())
            self.assertFalse(turn.research_found.is_set())
            release.set()
            self.assertTrue(wait_until(lambda: harness.has("_response_complete")))
            self.assertTrue(any(e.get("tool") == "play_tv" for e in harness.events))
            self.assertNotIn("research_preset_started", turn.metrics.marks)
        finally:
            release.set()
            harness.doCleanups()
