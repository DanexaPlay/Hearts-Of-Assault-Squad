"""Регрессии для Hearts Of Assault Squad v0.2.0-experimental.

Запуск из корня проекта через Run_Python.cmd tests/test_transfer_stability.py -v.
Можно также положить этот файл в tests/. Используются только временные папки,
синтетическая карта и имитация LiveHOI. Обе игры могут быть закрыты.
Проверки описывают желаемое поведение. На исходной версии часть из них падает.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
if ROOT.name == "tests":
    ROOT = ROOT.parent
if not (ROOT / "tests/test_live.py").is_file():
    ROOT = Path.cwd()
if not (ROOT / "tests/test_live.py").is_file():
    raise RuntimeError("Запусти тест из папки проекта, содержащей tests/test_live.py")
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from PIL import Image
import installer
from bridge.core import BridgeError, Ledger, digest, write_json, read_json
from bridge.transition import AutomaticTransfer, complete_native_return
from test_live import fixture


class TransferStability(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = read_json(ROOT / "config.example.json")
        self.cfg.update(hoi4=str(self.root / "game"), hoi4_user=str(self.root),
                        mow_progress=str(self.root / "profile/game_progress.set"),
                        native_return_mode="direct")
        self.enterContext(patch("bridge.core.config", return_value=self.cfg))
        self.enterContext(patch("bridge.formations.unit_definitions",
                                return_value={"infantry": {"max_strength": 100}}))
        self.enterContext(patch("bridge.native.NativeHOI.request",
                                side_effect=AssertionError("Unexpected network request")))
        self.live = self.enterContext(patch("bridge.live.LiveHOI")).return_value
        self.health = dict(paused=True, date="1936.1.1.1", game_hour=100)
        self.live.client.health.return_value = self.health
        self.worker = self.restart()
        self.pending = self.worker.request("HMB_REQUEST: country=GER seq=1 selection=native_v1")
        self.session = Path(self.pending["path"])

    def restart(self):
        return AutomaticTransfer(self.cfg, self.root / "sessions")

    def ready(self, winner):
        b, result, state = fixture(winner)
        b["snapshot_date"] = self.health["date"]
        result["battle_sha256"] = digest(json.dumps(b, sort_keys=True).encode())
        evidence = self.session / "mission.scn"
        evidence.write_bytes(b"synthetic evidence")
        result["evidence"].update(path=str(evidence), sha256=digest(evidence.read_bytes()))
        write_json(self.session / "battle.json", b)
        write_json(self.session / "result.json", result)
        ledger = Ledger(self.session / "ledger.sqlite")
        try:
            ledger.register(b)
        finally:
            ledger.db.close()
        self.pending.update(status="result_ready", battle_id=b["id"])
        self.worker._record()
        self.live.inspect.return_value = state
        self.live.apply.return_value = {"mock": True}
        return state

    def test_attacker_retreat_on_real_bitmap_reader(self):
        self.ready("attacker")
        folder = self.root / "game/map"
        folder.mkdir(parents=True)
        rows = [f"{i*10};{i};0;0;land;false;plains;1" for i in (1, 2, 3)]
        (folder / "definition.csv").write_text("\n".join(rows), encoding="utf8")
        with Image.new("RGB", (3, 1)) as img:
            img.putdata([(1, 0, 0), (2, 0, 0), (3, 0, 0)])
            img.save(folder / "provinces.bmp")
        complete_native_return(self.worker, self.cfg)
        self.live.apply.assert_called_once()
        plan = self.live.apply.call_args.args[0]
        self.assertEqual(plan["targets"]["2:51"]["province"], 30)

    def test_defender_success_is_not_replayed(self):
        self.ready("defender")
        complete_native_return(self.worker, self.cfg)
        with self.assertRaises(BridgeError):
            complete_native_return(self.restart(), self.cfg)
        self.live.apply.assert_called_once()

    def test_timeout_after_dispatch_never_replays_losses(self):
        self.ready("defender")
        self.live.apply.side_effect = BridgeError("timeout after dispatch")
        with self.assertRaises(BridgeError):
            complete_native_return(self.worker, self.cfg)
        with self.assertRaises(BridgeError):
            complete_native_return(self.restart(), self.cfg)
        self.live.apply.assert_called_once()

    def test_explicit_recheck_after_pause_restored_before_any_write(self):
        self.ready("defender")
        self.health["paused"] = False
        with self.assertRaises(BridgeError):
            complete_native_return(self.worker, self.cfg)
        self.live.apply.assert_not_called()
        self.health["paused"] = True
        complete_native_return(self.restart(), self.cfg)
        self.live.apply.assert_called_once()

    def test_snapshot_survives_worker_restart(self):
        name = "HMB_transition_" + self.session.name
        self.pending.update(native_capture_verified=True, native_save_name=name, requested_at_ns=0)
        self.worker._record()
        self.worker.saves.mkdir()
        target = self.worker.saves / (name + ".hoi4")
        target.write_bytes(b"HOI4txt\ngame_unique_id=campaign\nspeed=0\n")
        worker = self.restart()
        seen = [worker.find_fresh_snapshot() for _ in range(4)]
        self.assertIn(target.resolve(), seen, "The named snapshot was hidden by the new baseline")

    def test_explicit_install_path_overrides_saved_path(self):
        with patch.object(installer, "ROOT", self.root):
            write_json(self.root / "config.json", self.cfg)
            override = str(self.root / "alternative")
            args = SimpleNamespace(hoi4=override, mow=None, hoi4_user=None,
                                   mow_progress=None, non_interactive=True)
            self.assertEqual(Path(installer.discover(args)["hoi4"]), Path(override).resolve())

    def test_late_progress_record_does_not_stop_watcher(self):
        b, _, _ = fixture("attacker")
        self.pending.update(status="mission_loaded", requested_at_ns=0)
        self.worker._record()
        write_json(self.session / "battle.json", b)
        write_json(self.session / "roster.json", [])
        progress = Path(self.cfg["mow_progress"])
        folder = progress.parent / "save/autosave1"
        folder.mkdir(parents=True)
        progress.write_text("{}", encoding="utf8")
        mission = ('{mission {Tags "hmb_' + b["id"] + '" 0xf0001} '
                   '{Helpers {vars {"hmb_finished" {value 1}} {"hmb_winner" {value 1}}}}}')
        game = ('{game {Threads {trigger "hmb_score_win_attacker" '
                '{current "/3/"} {state "/3/" {delay 1}}}}}')
        (folder / "mission.scn").write_text(mission, encoding="utf8")
        (folder / "game.scn").write_text(game, encoding="utf8")
        self.assertIsNone(self.worker.collect_final())
        self.assertIsNone(self.worker.collect_final(), "Progress file is still from the prior save")
        self.assertFalse((self.session / "result.json").exists())
        entry = '{"single/hmb/battle:0" "HMB ' + b["id"] + '" "mission/outro_win"}'
        progress.write_text(entry, encoding="utf8")
        for _ in range(5):
            result = self.worker.collect_final()
            if result:
                break
        self.assertIsNotNone(result)
        self.assertEqual(result["winner"], "attacker")
        self.assertEqual(self.worker.pending["status"], "result_ready")


    def test_legacy_preflight_only_is_rechecked(self):
        from bridge.return_recovery import reconcile_direct
        self.ready("defender")
        self.pending["native_return_stage"]="applying_direct"
        self.worker._record()
        worker=self.restart()
        reconcile_direct(worker,self.cfg)
        self.live.apply.assert_not_called()
        complete_native_return(worker,self.cfg)
        self.live.apply.assert_called_once()

    def test_recover_after_sqlite_commit_before_json_publication(self):
        from bridge.return_recovery import reconcile_direct
        self.ready("defender")
        complete_native_return(self.worker,self.cfg)
        (self.session/"live-return.json").unlink()
        self.pending.update(native_return_stage="checking_direct",strategic_result_applied=False)
        self.worker._record()
        worker=self.restart()
        reconcile_direct(worker,self.cfg)
        self.assertTrue(worker.pending["strategic_result_applied"])
        self.assertEqual(read_json(self.session/"live-return.json")["stage"],"verified")
        self.live.apply.assert_called_once()

    def test_lost_reply_is_reconciled_only_by_reading_verified_flags(self):
        from bridge.return_recovery import reconcile_direct
        state=self.ready("defender")
        self.live.apply.side_effect=BridgeError("response lost")
        with self.assertRaises(BridgeError):complete_native_return(self.worker,self.cfg)
        worker=self.restart()
        with patch("bridge.return_recovery.LiveHOI") as mock:
            client=mock.return_value.client
            client.health.return_value=self.health
            client.request.return_value={"result":json.dumps(state)}
            with self.assertRaises(BridgeError):reconcile_direct(worker,self.cfg)
            self.assertFalse(worker.pending.get("strategic_result_applied"))
            state["flags"]["hmb_"+self.pending["battle_id"]]=1
            client.request.return_value={"result":json.dumps(state)}
            reconcile_direct(worker,self.cfg)
            query=client.request.call_args.args[1]
            self.assertIn("verify_result",query)
            self.assertNotIn("HMB_LIVE.apply",query)
            self.assertTrue(worker.pending["strategic_result_applied"])
            mock.return_value.apply.assert_not_called()
        self.live.apply.assert_called_once()


if __name__ == "__main__":
    unittest.main()
