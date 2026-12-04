# SPDX-License-Identifier: Unlicense
"""overpressure.serve: the app's requests, the settings, the disclaimer, runs and jobs with their events."""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import queue
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from typing import TYPE_CHECKING
from unittest import mock

from overpressure import disclaimer, keep, localconfig, serve, ssh, wifi
from overpressure import headset as headsets
from overpressure.headset import Action, AfterInstall, Found, Headset, Info, Param, Registry, Step, Workflow
from overpressure.install import Ask, Field, Option, Stage, Task

if TYPE_CHECKING:
    from collections.abc import Callable

TIMEOUT = 10.0  # seconds a test waits for an event before it fails


#: A Wi-Fi password in the tests: it must never come back out of the server.
SECRET = "correct horse 42"  # noqa: S105  # a test value, no real password


class Planned(Headset):
    """A headset with an installer of one stage."""

    info = Info("planned", "Planned headset", "SoC A")

    def commands(self):
        return {}

    def install_plan(self):
        return (Stage("s", "Stage", "", (Task("t", "Task", lambda _ctx: None),)),)

    def questions(self, workflow: str, found: Found | None = None):
        plug = Ask("plug-in", "action", "Connect it", "Plug it in.")
        connected = found is not None and found.state == headsets.MAKER
        return ((() if connected else (plug,)) + (wifi.ASK, ssh.PUBLIC_KEY)) if workflow == "install" else ()

    def steps(self):
        return (
            Step("build", "Build", "Image", ("x", "{target}"), "Builds.", params=(Param("target", "Target", "a"),)),
        )

    def after_install(self):
        return AfterInstall(
            "Put it on",
            "Ready.",
            (Action("Again", workflow="install"), Action("Build", step="build"), Action("Gone", step="nope")),
        )


class Blocked(Planned):
    """A headset whose install cannot run now."""

    info = Info("blocked", "Blocked headset")

    def workflow_problem(self, workflow: str) -> str:
        return f"{workflow} cannot run now"


class Restoring(Blocked):
    """A headset with a restore and a check, neither of which can run on this computer."""

    info = Info("restoring", "Restoring headset")

    def workflows(self):
        return (
            Workflow("install", "Install", "Installs."),
            Workflow("restore", "Restore", "Restores."),
            Workflow("check", "Check", "Checks."),
        )


class Looks(Planned):
    """A headset that looks at itself: in its maker's system, the install fitting it and a workflow it lacks."""

    info = Info("looks", "Looking headset")

    def assess(self) -> Found:
        return Found(headsets.MAKER, "Maker OS", "1.2", (("Bootloader", "Locked"),), ("install", "nope"))


class Lines(io.StringIO):
    """A stream whose written lines arrive in a queue, for a test to wait on."""

    def __init__(self) -> None:
        super().__init__()
        self.lines: queue.Queue[dict] = queue.Queue()
        self.kept: list[dict] = []  # messages a wait passed over, for the next waits

    def write(self, text: str) -> int:
        for line in text.splitlines():
            self.lines.put(json.loads(line))
        return len(text)

    def next(self, predicate: Callable[[dict], bool] = lambda _m: True) -> dict:
        """Return the first message PREDICATE accepts, in order; the others stay for the next waits."""
        for i, message in enumerate(self.kept):
            if predicate(message):
                return self.kept.pop(i)
        while True:
            message = self.lines.get(timeout=TIMEOUT)
            if predicate(message):
                return message
            self.kept.append(message)


class Base(unittest.TestCase):
    """A demo server on a queue of lines, with a fresh settings folder."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.out = Lines()
        self.environ: dict[str, str] = {}
        self.server = serve.Server(
            Registry({"planned": Planned(), "blocked": Blocked()}),
            self.out,
            demo=True,
            engines=serve.demo_engines(pace=0),
            pace=0,
            root=self.root,
            environ=self.environ,
        )
        self.ids = 0

    def request(self, request: str, /, **fields: object) -> dict:
        """Send one request and return its answer."""
        self.ids += 1
        self.server.respond(json.dumps({"id": self.ids, "request": request, **fields}))
        return self.out.next(lambda m: m.get("id") == self.ids)

    def job(self, answer: dict) -> tuple[list[dict], dict]:
        """Return a job's events up to its end, and its end."""
        job = answer["result"]["job"]
        seen = []
        while True:
            message = self.out.next(lambda m: m.get("job") == job)
            seen.append(message)
            if message["event"] == "job-ended":
                return seen, message


class AssessTest(Base):
    def test_the_demo_finds_the_headset_after_its_plug_in_in_the_state_asked_for(self):
        found = self.request("assess", codename="planned", first=True)["result"]
        self.assertEqual((found["state"], found["system"]), (headsets.MAKER, "PICO OS"))
        self.assertEqual(found["workflows"], ["install"])  # the demo's other workflows are not the headset's
        self.environ["OVERPRESSURE_DEMO_STATE"] = headsets.EDL
        self.assertEqual(self.request("assess", codename="planned")["result"]["state"], headsets.EDL)
        self.server.pace = 100.0  # a plug-in that takes time: nothing there yet
        self.assertEqual(self.request("assess", codename="planned", first=True)["result"]["state"], headsets.ABSENT)

    def test_a_headset_looks_at_itself_and_one_that_cannot_says_so(self):
        self.server.demo = False
        self.server.registry = Registry({"looks": Looks(), "planned": Planned()})
        found = {h["codename"]: h for h in self.request("headsets")["result"]["headsets"]}
        self.assertTrue(found["looks"]["assesses"])
        self.assertFalse(found["planned"]["assesses"])
        looked = self.request("assess", codename="looks")["result"]
        self.assertEqual(looked["facts"], [["Bootloader", "Locked"]])
        self.assertEqual(looked["workflows"], ["install"])
        self.assertFalse(self.request("assess", codename="planned")["result"]["assesses"])


class ServeTest(Base):
    def test_hello_names_the_protocol_and_the_disclaimer_due(self):
        result = self.request("hello")["result"]
        self.assertEqual(result["protocol"], "{}.{}".format(*serve.PROTOCOL))
        self.assertTrue(result["demo"])
        self.assertEqual(result["disclaimer"]["text"], disclaimer.TEXT)
        self.assertTrue(result["disclaimer"]["due"])
        self.assertFalse(result["disclaimer"]["accepted"])

    def test_disclaimer_unticked_shows_once_per_version(self):
        self.request("accept_disclaimer", every_start=False)
        self.assertEqual(self.environ.get(disclaimer.ENV), "1")
        self.assertFalse(self.request("hello")["result"]["disclaimer"]["due"])
        state = json.loads((self.root / serve.STATE).read_text(encoding="utf-8"))
        state["disclaimer_seen"] = "an older version"
        (self.root / serve.STATE).write_text(json.dumps(state), encoding="utf-8")
        self.assertTrue(self.request("hello")["result"]["disclaimer"]["due"])

    def test_disclaimer_ticked_shows_on_every_start(self):
        self.request("accept_disclaimer", every_start=True)
        self.assertTrue(self.request("hello")["result"]["disclaimer"]["due"])

    def test_settings_keep_the_appearance_and_refuse_another(self):
        self.assertEqual(self.request("settings")["result"]["appearance"], "system")
        self.assertEqual(self.request("set_settings", appearance="dark")["result"]["appearance"], "dark")
        self.assertEqual(self.request("settings")["result"]["appearance"], "dark")
        self.assertIn("error", self.request("set_settings", appearance="pink"))
        # The owner's settings file keeps them; what the app remembers stays in its own.
        self.assertEqual(localconfig.owner_settings(self.root)["appearance"], "dark")
        self.assertEqual(self.request("settings")["result"]["folder"], str(self.root))

    def test_a_skipped_app_update_is_remembered_by_the_app_not_the_owners_settings(self):
        self.assertEqual(self.request("settings")["result"]["update_skipped"], "")
        found = self.request("set_settings", update_skipped="2026.12.1b3")["result"]
        self.assertEqual(found["update_skipped"], "2026.12.1b3")
        self.assertEqual(self.request("settings")["result"]["update_skipped"], "2026.12.1b3")
        state = json.loads((self.root / serve.STATE).read_text(encoding="utf-8"))
        self.assertEqual(state["update_skipped"], "2026.12.1b3")
        self.assertNotIn("update_skipped", localconfig.owner_settings(self.root))
        self.request("accept_disclaimer", every_start=False)  # what else the app remembers keeps it
        self.assertEqual(self.request("settings")["result"]["update_skipped"], "2026.12.1b3")
        self.assertEqual(self.request("set_settings", update_skipped="")["result"]["update_skipped"], "")

    def test_an_earlier_apps_appearance_still_counts(self):
        (self.root / "out").mkdir(exist_ok=True)
        (self.root / serve.STATE).write_text('{"appearance": "light", "disclaimer_seen": "1"}', encoding="utf-8")
        found = self.request("settings")["result"]
        self.assertEqual((found["appearance"], found["disclaimer_seen"]), ("light", "1"))

    def test_the_owners_ssh_key_is_a_public_key_file(self):
        public, private = self.root / "id.pub", self.root / "id"
        public.write_text("ssh-ed25519 AAAA me@pc\n", encoding="utf-8")
        private.write_text("-----BEGIN OPENSSH PRIVATE KEY-----\n", encoding="utf-8")
        self.assertIn("no public key", self.request("set_settings", ssh_public_key=str(private))["error"])
        self.assertIn("error", self.request("set_settings", ssh_public_key=str(self.root / "none.pub")))
        found = self.request("set_settings", ssh_public_key=str(public), disclaimer_every_start=False)["result"]
        self.assertEqual((found["ssh_public_key"], found["disclaimer_every_start"]), (str(public), False))

        @dataclasses.dataclass
        class Example(localconfig.DeviceSettings):
            PREFIX = "EXAMPLE_"

        with mock.patch.object(localconfig, "ROOT", self.root):
            self.assertEqual(localconfig.load(Example, environ={}).ssh_public_key, str(public))  # every headset's
        self.assertEqual(self.request("set_settings", ssh_public_key="")["result"]["ssh_public_key"], "")

    def test_the_owners_private_key_is_kept_by_its_location(self):
        private, public = self.root / "id", self.root / "id.pub"
        private.write_text("-----BEGIN OPENSSH PRIVATE KEY-----\n", encoding="utf-8")
        public.write_text("ssh-ed25519 AAAA me@pc\n", encoding="utf-8")
        self.assertIn("public half", self.request("set_settings", ssh_private_key=str(public))["error"])
        self.assertIn("error", self.request("set_settings", ssh_private_key=str(self.root / "none")))
        found = self.request("set_settings", ssh_private_key=str(private))["result"]
        self.assertEqual(found["ssh_private_key"], str(private))
        self.assertEqual(self.request("settings")["result"]["ssh_private_key"], str(private))
        self.assertEqual(self.request("set_settings", ssh_private_key="")["result"]["ssh_private_key"], "")

    def test_the_wifi_is_kept_protected_and_never_sent_back(self):
        found = self.request("set_settings", wifi_ssid=" Home ", wifi_password=SECRET)["result"]
        self.assertEqual((found["wifi_ssid"], found["wifi_saved"]), ("Home", True))
        self.assertNotIn(SECRET, json.dumps(found))
        kept = localconfig.owner_settings(self.root)[serve.WIFI_PASSWORD]
        self.assertNotIn(SECRET, kept)
        self.assertEqual(keep.unseal(kept), SECRET)
        self.assertNotIn(SECRET, (self.root / localconfig.OWNER_FILE).read_text(encoding="utf-8"))
        forgot = self.request("set_settings", wifi_ssid="", wifi_password="")["result"]
        self.assertEqual((forgot["wifi_ssid"], forgot["wifi_saved"]), ("", False))

    def test_a_pasted_key_is_kept_as_the_owners_and_anything_else_refused(self):
        line = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEhoT4Dqk3p3V5u2t2XnHgx0bQ8E7M0p6o6sQpQf1x8k me@pc"
        found = self.request("set_settings", ssh_public_key_line=line)["result"]
        self.assertEqual(Path(found["ssh_public_key"]).read_text(encoding="utf-8").strip(), line)
        self.assertIn("no public key", self.request("set_settings", ssh_public_key_line="hello there")["error"])

    def test_the_questions_come_with_what_is_kept_and_the_start_fills_in_a_kept_secret(self):
        line = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEhoT4Dqk3p3V5u2t2XnHgx0bQ8E7M0p6o6sQpQf1x8k me@pc"
        self.request("set_settings", wifi_ssid="Home", wifi_password=SECRET, ssh_public_key_line=line)
        questions = {q["id"]: q for q in self.request("plan", codename="planned")["result"]["questions"]}
        self.assertEqual(list(questions), ["plug-in", "wifi", "ssh-key"])
        ssid, password = questions["wifi"]["fields"]
        self.assertEqual((ssid["value"], ssid["setting"]), ("Home", "wifi_ssid"))
        self.assertEqual((password["value"], password["saved"]), ("", True))  # a secret never goes out
        self.assertEqual(questions["ssh-key"]["fields"][0]["value"], line)
        self.assertNotIn(SECRET, json.dumps(questions))
        early = self.server.early_answers(
            Planned(),
            "install",
            {
                "plug-in": {"accepted": True, "values": {}},
                "wifi": {"accepted": True, "values": {"ssid": "Home", "password": None}},
                "ssh-key": {"accepted": True, "values": {"key": None}},
                "elsewhere": {"accepted": True, "values": {}},
            },
        )
        self.assertEqual(early["wifi"]["values"], {"ssid": "Home", "password": SECRET})
        self.assertEqual(early["ssh-key"]["values"], {"key": line})
        self.assertEqual(sorted(early), ["plug-in", "ssh-key", "wifi"])  # only the workflow's own questions

    def test_a_question_only_the_look_brought_keeps_its_answer_for_the_engine(self):
        # The restore of a headset another computer installed asks how it reaches it: the look brings that question.
        way = Ask("way", "form", "Way in", "How.", fields=(Field("way", "Way", options=(Option("key", "Key"),)),))

        class Looked(Planned):
            def questions(self, workflow: str, found: Found | None = None) -> tuple[Ask, ...]:
                looked = found is not None and found.state == headsets.MAKER
                return ((way,) if looked else ()) + tuple(super().questions(workflow, found))

        self.request("assess", codename="planned", first=True)
        given = {"way": {"accepted": True, "values": {"way": "key"}}}
        with mock.patch.object(serve, "LOOK_FRESH", -1):  # however old the look is by the start
            early = self.server.early_answers(Looked(), "install", given)
        self.assertEqual(early["way"]["values"], {"way": "key"})
        self.assertNotIn("way", self.server.early_answers(Looked(), "install", {}))  # not answered: not invented

    def test_what_the_look_shows_is_not_asked_and_still_answered_for_the_engine(self):
        ids = [q["id"] for q in self.request("plan", codename="planned")["result"]["questions"]]
        self.assertEqual(ids[0], "plug-in")  # nothing looked at yet: everything is asked
        self.assertEqual(self.request("assess", codename="planned", first=True)["result"]["state"], headsets.MAKER)
        ids = [q["id"] for q in self.request("plan", codename="planned")["result"]["questions"]]
        self.assertEqual(ids, ["wifi", "ssh-key"])  # the headset answers already: no "Connect it"
        early = self.server.early_answers(Planned(), "install", {"wifi": {"accepted": True, "values": {}}})
        self.assertEqual(early["plug-in"], {"answer": "plug-in", "accepted": True, "values": {}})  # the engine's
        self.assertNotIn("ssh-key", early)  # a form is never answered for the owner
        with mock.patch.object(serve, "LOOK_FRESH", -1):  # a look too old counts for nothing
            ids = [q["id"] for q in self.request("plan", codename="planned")["result"]["questions"]]
            # ... but the start still answers the action the page did not show: its look went stale on the way
            # (the headset's page looks no more once the workflow's opens), and the engine asked it mid-run.
            early = self.server.early_answers(Planned(), "install", {"wifi": {"accepted": True, "values": {}}})
        self.assertEqual(ids[0], "plug-in")
        self.assertTrue(early["plug-in"]["accepted"])

    def test_headsets_list_the_catalogue_and_the_registry(self):
        found = {h["codename"]: h for h in self.request("headsets")["result"]["headsets"]}
        self.assertIn("phoenix", found)  # the catalogue's, downloaded or not
        self.assertEqual(found["planned"]["soc"], "SoC A")
        self.assertEqual([w["key"] for w in found["planned"]["workflows"]], ["install"])
        self.assertEqual(found["planned"]["workflows"][0]["problem"], "")
        self.assertEqual(found["blocked"]["workflows"][0]["problem"], "install cannot run now")

    def test_unknown_requests_and_bad_lines_are_answered(self):
        self.assertIn("error", self.request("nonsense"))
        self.server.respond("not json")
        self.assertEqual(self.out.next(), {"id": None, "error": "not JSON"})

    def test_a_run_needs_the_disclaimer_a_headset_and_a_runnable_workflow(self):
        self.assertIn("disclaimer", self.request("start", codename="planned")["error"])
        self.request("accept_disclaimer", every_start=True)
        self.assertIn("no headset", self.request("start", codename="nope")["error"])
        self.assertIn("no workflow", self.request("start", codename="planned", workflow="nope")["error"])
        self.assertEqual(self.request("start", codename="blocked")["error"], "install cannot run now")

    def test_a_run_streams_its_events_with_its_id_after_its_answer(self):
        self.request("accept_disclaimer", every_start=True)
        run = self.request("start", codename="planned")["result"]["run"]
        self.assertIn("error", self.request("start", codename="planned"))  # one at a time
        self.assertEqual(self.out.next(lambda m: "event" in m)["event"], "plan")
        while True:
            message = self.out.next(lambda m: "event" in m)
            self.assertEqual(message["run"], run)
            if message["event"] == "ask":
                self.request("answer", run=run, answer=message["id"], accepted=True, values={})
            if message["event"] == "exited":
                break
        self.assertEqual(self.request("start", codename="planned")["result"]["run"], "run-2")  # free again

    def test_stop_ends_the_run(self):
        self.request("accept_disclaimer", every_start=True)
        run = self.request("start", codename="planned")["result"]["run"]
        self.assertIn("error", self.request("stop", run="another"))
        self.out.next(lambda m: m.get("event") == "ask")  # the demo waits for the headset
        self.assertEqual(self.request("stop", run=run), {"id": self.ids, "result": {}})
        finished = self.out.next(lambda m: m.get("event") == "finished")
        self.assertEqual(finished["status"], "stopped")
        self.out.next(lambda m: m.get("event") == "exited")

    def test_the_end_of_input_stops_a_run(self):
        self.request("accept_disclaimer", every_start=True)
        self.server.respond(json.dumps({"id": 99, "request": "start", "codename": "planned"}))
        self.out.next(lambda m: m.get("event") == "ask")
        done = threading.Event()
        threading.Thread(target=lambda: (self.server.serve(io.StringIO("")), done.set()), daemon=True).start()
        self.assertEqual(self.out.next(lambda m: m.get("event") == "finished")["status"], "stopped")
        self.assertTrue(done.wait(TIMEOUT))


class JobsTest(Base):
    """The requests besides a run, in the demo: nothing is fetched, written or run."""

    def test_the_catalogue_names_headsets_in_development(self):
        found = {h["codename"]: h for h in self.request("headsets")["result"]["headsets"]}
        self.assertTrue(found["hollywood"]["development"])
        self.assertEqual(found["phoenix"]["year"], 2022)
        self.assertIn("error", self.request("download", codename="hollywood"))  # stable: it has no releases
        self.assertEqual(self.request("releases", codename="hollywood")["result"]["releases"], [])
        _events, end = self.job(self.request("download", codename="hollywood", channel="preview"))
        self.assertEqual(end["code"], 0)
        found = {h["codename"]: h for h in self.request("headsets")["result"]["headsets"]}
        self.assertEqual(found["hollywood"]["downloaded"], "preview (main)")

    def test_releases_come_later_from_a_thread(self):
        result = self.request("releases", codename="phoenix")["result"]
        self.assertEqual(result["releases"][0]["version"], serve.DEMO_RELEASES[0][0])

    def test_a_download_is_a_job_and_the_headset_has_it_after(self):
        answer = self.request("download", codename="phoenix", channel="beta")
        events, end = self.job(answer)
        self.assertEqual(end["code"], 0)
        self.assertIn("job-progress", {e["event"] for e in events})
        found = {h["codename"]: h for h in self.request("headsets")["result"]["headsets"]}
        self.assertEqual(found["phoenix"]["downloaded"], f"release {serve.DEMO_RELEASES[0][0]}")
        self.assertEqual(found["phoenix"]["channel"], "beta")
        self.assertEqual(self.request("updates")["result"]["updates"], {})

    def test_releases_name_the_branches_and_a_branch_downloads(self):
        result = self.request("releases", codename="phoenix")["result"]
        self.assertEqual(result["branches"], list(serve.DEMO_BRANCHES))
        self.assertIn("not a branch name", self.request("download", codename="phoenix", branch="../x")["error"])
        _events, end = self.job(self.request("download", codename="phoenix", channel="stable", branch="feat/assess"))
        self.assertEqual(end["code"], 0)
        found = {h["codename"]: h for h in self.request("headsets")["result"]["headsets"]}
        self.assertEqual(
            (found["phoenix"]["downloaded"], found["phoenix"]["channel"]), ("branch feat/assess", "preview")
        )
        record = self.request("releases", codename="phoenix")["result"]["record"]
        self.assertEqual(record["branch"], "feat/assess")

    def test_one_thing_at_a_time(self):
        self.request("accept_disclaimer", every_start=True)
        self.request("start", codename="planned")
        self.out.next(lambda m: m.get("event") == "ask")  # the run waits
        self.assertIn("installer is running", self.request("download", codename="phoenix")["error"])
        self.assertIn("error", self.request("run_step", codename="planned", step="build"))
        self.assertIn("error", self.request("save_logs", codename="planned", path="logs.zip"))

    def test_the_plan_tells_what_an_earlier_run_did(self):
        stages = self.request("plan", codename="planned")["result"]["stages"]
        statuses = [t["status"] for s in stages for t in s["tasks"]]
        self.assertIn("done", statuses)  # the demo starts as if all but the last stage were done
        self.assertEqual(statuses[-1], "pending")
        earlier = self.request("plan", codename="planned")["result"]["earlier"]
        self.assertEqual(earlier["status"], "stopped")  # and that run stopped, with when
        self.assertIn("at", earlier)
        self.assertIsNone(self.request("plan", codename="planned", workflow="upgrade")["result"]["earlier"])

    def test_a_request_that_fails_is_answered_and_the_server_goes_on(self):
        with mock.patch.object(Planned, "finished_page", side_effect=RuntimeError("broken")):
            answer = self.request("finished_page", codename="planned", workflow="install")
        self.assertEqual(answer["error"], "RuntimeError: broken")
        self.assertTrue(self.request("hello")["result"]["demo"])

    def test_the_demos_restore_asks_its_own_backups_and_every_workflow_plans(self):
        self.server.registry = Registry({"restoring": Restoring()})
        self.request("accept_disclaimer", every_start=True)

        def problems() -> dict[str, str]:
            found = {h["codename"]: h for h in self.request("headsets")["result"]["headsets"]}
            return {w["key"]: w["problem"] for w in found["restoring"]["workflows"]}

        self.assertEqual(
            problems(), {"install": "install cannot run now", "restore": "", "check": "check cannot run now"}
        )
        self.server.demo_backups = []
        self.assertIn("no backup", problems()["restore"])
        self.server.demo = False
        self.assertEqual(problems()["restore"], "restore cannot run now")
        self.server.demo = True
        self.server.demo_backups = [{"name": "b", "size": 1, "made": 0, "ours": True, "active": True}]
        for workflow in ("restore", "check"):
            self.server.registry = Registry({"restoring": Restoring()})
            plan = self.request("plan", codename="restoring", workflow=workflow)
            self.assertIn("result", plan, plan)
            self.assertTrue(plan["result"]["stages"], workflow)

    def test_the_finished_page_keeps_the_actions_it_can_offer(self):
        page = self.request("finished_page", codename="planned", workflow="install")["result"]
        self.assertEqual(page["title"], "Put it on")
        self.assertEqual([a["label"] for a in page["actions"]], ["Again", "Build"])

    def test_the_backup_export_and_the_logs_are_jobs(self):
        self.assertTrue(self.request("backup", codename="planned")["result"]["present"])
        self.assertIn("error", self.request("backup_export", codename="planned", path=""))
        _events, end = self.job(self.request("backup_export", codename="planned", path="b.tar"))
        self.assertEqual(end["code"], 0)
        _events, end = self.job(self.request("save_logs", codename="planned", path="logs.zip"))
        self.assertEqual(end["kind"], "logs")

    def test_several_backups_the_way_back_chosen_and_one_deleted(self):
        listed = self.request("backup", codename="planned")["result"]["backups"]
        self.assertEqual([(b["name"], b["active"]) for b in listed], [("stock-demo", True), ("stock-20261016", False)])
        self.assertIn("error", self.request("backup_use", codename="planned"))
        _events, end = self.job(self.request("backup_use", codename="planned", name="stock-20261016"))
        self.assertEqual((end["kind"], end["code"]), ("use", 0))
        listed = self.request("backup", codename="planned")["result"]["backups"]
        self.assertEqual([b["name"] for b in listed if b["active"]], ["stock-20261016"])
        self.assertIn("error", self.request("backup_delete", codename="planned", name="stock-20261016"))
        self.assertEqual(self.request("backup_delete", codename="planned", name="stock-demo")["result"], {})
        listed = self.request("backup", codename="planned")["result"]["backups"]
        self.assertEqual([b["name"] for b in listed], ["stock-20261016"])
        _events, end = self.job(self.request("backup_export", codename="planned", path="b.tar", name="stock-20261016"))
        self.assertEqual(end["code"], 0)

    def test_steps_their_command_and_a_run(self):
        groups = self.request("steps", codename="planned")["result"]["groups"]
        self.assertEqual(groups[0]["steps"][0]["checks"], True)  # the dependency checks first
        build = next(s for g in groups for s in g["steps"] if s["key"] == "build")
        self.assertEqual(build["params"][0]["value"], "a")
        command = self.request("command", codename="planned", step="build", values={"target": "b"})["result"]
        self.assertTrue(command["command"].endswith("x b"))
        self.assertIn("error", self.request("command", codename="planned", step="nope"))
        events, end = self.job(self.request("run_step", codename="planned", step="build", values={}))
        self.assertTrue(events[0]["line"].startswith("$ "))
        self.assertTrue(events[0]["line"].endswith("x b"))  # the values stay
        self.assertEqual(end["code"], 0)

    def test_a_step_can_be_stopped(self):
        # A demo step paced to outlast the test: at pace 0 it could end before the stop, which then finds no job.
        self.server.pace = 1000
        answer = self.request("run_step", codename="planned", step="build")
        self.assertIn("error", self.request("stop_job", job="another"))
        self.assertEqual(self.request("stop_job", job=answer["result"]["job"])["result"], {})
        _events, end = self.job(answer)
        self.assertEqual(end["code"], 1)  # stopped, not run to its end

    def test_a_plan_that_hangs_ends_its_engine_and_says_so(self):
        class Silent:
            def __init__(self) -> None:
                self.items: queue.Queue = queue.Queue()
                self.ended = False

            def start(self, _extra: list[str], _early: dict | None = None) -> None:
                pass

            def end(self) -> None:
                self.ended = True

        silent = Silent()
        with (
            mock.patch.object(self.server, "engines", return_value=silent),
            mock.patch.object(serve, "PLAN_SECONDS", 0.1),
        ):
            answer = self.request("plan", codename="planned")
        self.assertIn("did not come within", answer["error"])
        self.assertTrue(silent.ended)  # no engine stays behind

    def test_the_end_of_input_waits_for_a_job_and_stops_only_one_that_may_stop(self):
        # The app has gone: a step that writes ends by itself, one that does not is stopped; either is read to its
        # end, so that its program never meets a closed pipe, and the server returns only then.
        class Source:
            def __init__(self) -> None:
                self.items: queue.Queue = queue.Queue()
                self.stopped = False

            def stop(self) -> None:
                self.stopped = True
                self.items.put(("exit", 1))

        for writes in (True, False):
            source = Source()
            self.server.start_job("step", "planned", source, writes=writes)
            for after in self.server.after:
                after()
            self.server.after.clear()
            if writes:  # the write ends a moment later, by itself
                threading.Timer(0.3, lambda source=source: source.items.put(("exit", 0))).start()
            self.assertEqual(self.server.serve(io.StringIO("")), 0)
            self.assertIsNone(self.server.job)  # waited for to its end
            self.assertEqual(source.stopped, not writes)

    def test_checks_come_later(self):
        checks = self.request("checks", codename="planned")["result"]["checks"]
        self.assertIn("missing", {c["status"] for c in checks})

    def test_carry_over_is_offered_in_the_demo_only_when_asked(self):
        self.assertEqual(self.request("carry_over")["result"]["from"], "")
        self.environ["OVERPRESSURE_DEMO_CARRY_OVER"] = "1"
        offered = self.request("carry_over")["result"]
        self.assertTrue(offered["from"].endswith(serve.DEMO_EARLIER))
        events, end = self.job(self.request("carry", **{"from": offered["from"]}))
        self.assertEqual(end["code"], 0)
        fractions = [e["fraction"] for e in events if e["event"] == "job-progress"]
        self.assertEqual(fractions[-1], 1.0)  # a bar, not a wait
        brought = [e["line"] for e in events if e["event"] == "job-line" and e["line"].startswith(serve.BROUGHT)]
        self.assertIn(serve.BROUGHT + "the backup (backup/, moved)", brought)
        self.environ["OVERPRESSURE_DEMO_CARRY_OVER"] = "ask"
        self.assertEqual(self.request("carry_over")["result"]["ask"], True)  # the app asks for the folder


class AppCarryOverTest(Base):
    """The app's data folder (a root apart from overpressure's own files): it asks for the earlier folder."""

    def setUp(self) -> None:
        super().setUp()
        self.server.demo = False

    def test_a_fresh_data_folder_asks_and_a_chosen_folder_is_checked(self):
        with mock.patch.object(serve.carryover, "portable_places", return_value=[]):
            answer = self.request("carry_over")["result"]
        self.assertEqual((answer["from"], answer["ask"]), ("", True))
        refused = self.request("carry_check", **{"from": str(self.root)})
        self.assertIn("already", refused["error"])
        old = self.root.parent / "overpressure-earlier"
        (old / "overpressure").mkdir(parents=True, exist_ok=True)
        self.addCleanup(lambda: shutil.rmtree(old, ignore_errors=True))
        (old / "overpressure" / "__init__.py").write_text("", encoding="utf-8")
        (old / "pyproject.toml").write_text("", encoding="utf-8")
        (old / ".env").write_text("PICO4_ADB_SERIAL=A1\nPICO4_EDL=cache/edl-ng/edl-ng.exe\n", encoding="utf-8")
        (old / "out" / "dev").mkdir(parents=True)
        for name in ("id_ed25519", "id_ed25519.pub", "installed.json"):
            (old / "out" / "dev" / name).write_text(name, encoding="utf-8")
        checked = self.request("carry_check", **{"from": str(old)})["result"]
        self.assertIn(str(old), checked["question"])
        events, end = self.job(self.request("carry", **{"from": str(old)}))
        self.assertEqual(end["code"], 0)
        brought = serve.BROUGHT + "your settings and what overpressure knows about the headset"
        self.assertIn(brought, [e.get("line") for e in events])
        self.assertIn(serve.BROUGHT + "the headset's SSH key and records (out/dev)", [e.get("line") for e in events])
        self.assertTrue((self.root / "out" / "dev" / "id_ed25519").is_file())
        self.assertTrue((self.root / "out" / "dev" / "installed.json").is_file())
        self.assertTrue([e for e in events if e["event"] == "job-progress" and e["fraction"] == 1.0])
        self.assertEqual(localconfig.records(self.root), {"PICO4_ADB_SERIAL": "A1"})  # not where its edl-ng was
        self.assertFalse((self.root / ".env").exists())
        self.assertIn("already", self.request("carry", **{"from": str(self.root)})["error"])  # refused, no job


class AppUpdateTest(Base):
    def test_the_demo_offers_an_update_only_when_asked(self):
        self.assertIsNone(self.request("app_update")["result"]["update"])
        self.environ["OVERPRESSURE_DEMO_APP_UPDATE"] = "1"
        answer = self.request("app_update")["result"]
        self.assertEqual((answer["update"]["version"], answer["installs"]), ("2026.12.0", True))

    def test_the_newest_release_with_the_app_and_whether_this_one_installs_it(self):
        self.server.demo = False
        newer = serve.appupdate.Update("2099.1.0", "2099.1.0", "https://example.invalid/m.json", "", "")
        with mock.patch.object(serve.appupdate, "check", return_value=newer):
            answer = self.request("app_update")["result"]
        self.assertEqual(answer["update"]["manifest"], "https://example.invalid/m.json")
        self.assertFalse(answer["installs"])  # a checkout: its release's page, not an install
        with mock.patch.object(serve.appupdate, "check", side_effect=OSError("offline")):
            self.assertIsNone(self.request("app_update")["result"]["update"])


class FirstSetupTest(Base):
    def test_hello_says_when_the_app_starts_with_its_first_setup(self):
        self.assertFalse(self.request("hello")["result"]["first_setup"])
        self.environ["OVERPRESSURE_DEMO_CARRY_OVER"] = "ask"
        self.assertTrue(self.request("hello")["result"]["first_setup"])
        self.server.demo = False  # a fresh app data folder (apart from overpressure's own files)
        self.assertTrue(self.request("hello")["result"]["first_setup"])
        (self.root / ".env").write_text("x=1\n", encoding="utf-8")
        self.assertFalse(self.request("hello")["result"]["first_setup"])  # it has the owner's data

    def test_the_search_answers_later_and_the_server_answers_meanwhile(self):
        self.server.demo = False
        searching, done = threading.Event(), threading.Event()

        def search(*_args: object) -> None:
            searching.set()
            done.wait(10)

        with mock.patch.object(serve.carryover, "previous", side_effect=search):
            self.ids += 1
            asked = self.ids
            self.server.respond(json.dumps({"id": asked, "request": "carry_over"}))
            self.assertTrue(searching.wait(5))
            self.assertIn("result", self.request("settings"))  # not behind the search
            done.set()
            answer = self.out.next(lambda m: m.get("id") == asked)["result"]
        self.assertEqual((answer["from"], answer["ask"]), ("", True))


class MainTest(unittest.TestCase):
    def test_json_is_required(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(serve.main([], Registry()), 2)
            self.assertEqual(serve.main(["--json", "--other"], Registry()), 2)


if __name__ == "__main__":
    unittest.main()
