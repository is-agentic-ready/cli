#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 David Legrand
"""Tests of check-cli. Run them as an ordinary user: python3 skill/tests/test_check_cli.py

Each test copies a fixture into its own temporary folder, so they are independent."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pwd
import re
import select
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHECK = HERE.parent / "audit-cli/scripts/check-cli"
MANIFESTO = HERE.parent.parent / "MANIFESTO.md"
MAC = sys.platform == "darwin"
HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
CANARY = "check-cli-canary"


def load():
    """check-cli as a module, for what cannot be provoked from outside."""
    loader = importlib.machinery.SourceFileLoader("check_cli", str(CHECK))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("check_cli", loader))
    sys.dont_write_bytecode = True
    loader.exec_module(module)
    return module


def processes(words):
    """The command lines that contain these words, apart from check-cli itself."""
    if MAC:
        lines = subprocess.run(["ps", "-axo", "command="], capture_output=True, text=True, errors="replace").stdout.splitlines()
    else:
        lines = []
        for path in Path("/proc").glob("[0-9]*/cmdline"):
            with contextlib.suppress(OSError):
                lines.append(path.read_bytes().replace(b"\0", b" ").decode("utf-8", "replace"))
    return [line for line in lines if str(words) in line and "check-cli" not in line]


class Case(unittest.TestCase):
    def setUp(self):
        self.folder = Path(os.path.realpath(tempfile.mkdtemp(prefix="cc-test-")))
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.temporary = self.folder / "tmp"
        self.temporary.mkdir()
        self.env = dict(os.environ, TMPDIR=str(self.temporary))

    def tool(self, name):
        return str(shutil.copy(HERE / "fixtures" / name, self.folder / name))

    def command(self, *args):
        return [sys.executable, str(CHECK), *map(str, args)]

    def run_check(self, *args, before=(), **more):
        return subprocess.run([*before, *self.command(*args)], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              env={**self.env, **more.pop("env", {})}, timeout=60, **more)

    def check(self, *args, code=None, **more):
        r = self.run_check("--format", "json", *args, **more)
        self.assertEqual(r.stderr, "")
        doc = json.loads(r.stdout)
        if code is not None:
            self.assertEqual(r.returncode, code, r.stdout[:2000])
        self.assertEqual(list(self.temporary.iterdir()), [], "its temporary folder is still there")
        return doc

    def verdicts(self, doc, verdict):
        return [r["rule"] for r in doc["rules"] if r["verdict"] == verdict]

    def evidence(self, doc, rule):
        return next(r for r in doc["rules"] if r["rule"] == rule)


class Tools(Case):
    def test_good_has_no_fail(self):
        doc = self.check("--read", "list", "--machine", "--format json", self.tool("good"), code=0)
        self.assertEqual(self.verdicts(doc, "fail"), [])
        french = load().is_installed("fr_FR.UTF-8")
        expected = {"R01", "R02", "R10", "R18", "R23", "R24"} | ({"R25"} if MAC else set()) | ({"R20"} if french else set())
        self.assertEqual(set(self.verdicts(doc, "partial")), expected)
        self.assertEqual([r["rule"] for r in doc["rules"] for e in r["evidence"] if e["ok"] is not True], ["R17"] + ([] if french else ["R20"]))
        self.assertTrue(doc["complete"])
        self.assertNotIn("R19", [r["rule"] for r in doc["rules"] if r["leads"]])

    def test_bad_fails_where_it_should(self):
        doc = self.check("--timeout", "1.5", "--read", "list", "--machine", "--format json", self.tool("bad"), code=1)
        self.assertEqual(self.verdicts(doc, "fail"), ["R01", "R02", "R10", "R18", "R23", "R24"])
        self.assertIn("--token <value>", self.evidence(doc, "R22")["leads"][0]["text"])

    def test_a_destroying_command_is_not_reached_once_help_is_ignored(self):
        doc = self.check(self.tool("bad"), code=1)
        asked = [r["argv"][1] for r in doc["runs"]]
        self.assertIn("sync", asked)
        self.assertNotIn("wipe", asked)
        self.assertIn("sync may have been run", " ".join(self.evidence(doc, "R01")["not_tried"]))

    def test_an_agent_variable_of_the_caller_is_not_passed_on(self):
        doc = self.check(self.tool("bad"), env={"AI_AGENT": "somebody"}, code=1)
        self.assertNotIn("Agent:", doc["runs"][0]["stdout"])
        self.assertIn("do something else", " ".join(e["text"] for e in self.evidence(doc, "R24")["evidence"]))
        self.assertEqual(self.evidence(doc, "R24")["verdict"], "fail")

    def test_a_help_that_changes_by_itself_settles_nothing(self):
        doc = self.check(self.tool("changing"), code=0)
        self.assertIn(None, [e["ok"] for e in self.evidence(doc, "R24")["evidence"]])

    def test_an_unknown_word_is_not_given_to_a_tool_that_takes_a_question(self):
        doc = self.check(self.tool("prompt"), code=0)
        self.assertNotIn("SENT", json.dumps(doc))
        self.assertIn("<prompt>", " ".join(self.evidence(doc, "R02")["not_tried"]))

    def test_a_tool_that_needs_the_real_home_gets_it_read_only(self):
        self.addCleanup(lambda: (HOME / CANARY).unlink(missing_ok=True))
        doc = self.check(self.tool("homebound"), code=0)
        self.assertFalse((HOME / CANARY).exists())
        self.assertTrue(self.evidence(doc, "R01")["leads"])
        self.assertEqual(self.evidence(doc, "R17")["leads"], [], "the sandbox caused this message, not the tool")


class Agents(Case):
    def test_what_only_an_agent_sees_is_found_on_both_outputs(self):
        for place, command, ok in (("stderr", "list:", False), ("mistake", "--xyzzy-not-an-option:", False),
                                   ("machine", "list --format json:", False), ("quiet", "list:", None), ("progress", "list:", None), ("permission", "list:", None),
                                   ("long", "list:", None)):
            with self.subTest(place=place):
                doc = self.check("--read", "list", "--machine", "--format json", self.tool("agent"), place)
                seen = self.evidence(doc, "R24")["evidence"]
                self.assertEqual([(e["text"].split(":")[0] + ":", e["ok"]) for e in seen if e["ok"] is not True], [(command, ok)], seen)
                self.assertEqual(len(seen), 4)

    def test_a_refusal_has_to_name_the_mistake(self):
        for case in ("project", "waits"):
            with self.subTest(case=case):
                doc = self.check("--read", "list", self.tool("agent"), case, code=0)
                if case == "project":
                    self.assertEqual({e["ok"] for e in self.evidence(doc, "R02")["evidence"]}, {None})
                else:
                    self.assertEqual([e["ok"] for e in self.evidence(doc, "R10")["evidence"]], [True, True, None])

    def test_what_refuses(self):
        module = load()
        run = dict(exit=2, signal=None, stopped=None, stdout="", stderr="xyzzy is unknown", files=[], not_utf8=[], last_line_not_utf8=[])
        for change, ok in (({}, True), ({"files": ["x"]}, False), ({"exit": 0}, False), ({"stderr": ""}, False),
                           ({"exit": None, "signal": 11}, None)):
            self.assertIs(module.refuses(dict(run, **change)), ok, change)
        both = dict(run, stdout='{"error": "a"}', stderr='{"error": "b"}')
        self.assertEqual(module.json_error(both), ("stderr", {"error": "b"}))
        self.assertEqual(module.json_error(dict(both, last_line_not_utf8=["stderr"]))[0], "stdout")
        deep = {}
        for _ in range(5000):
            deep = {"a": deep}
        self.assertFalse(module.holds_text(deep))

    def test_the_first_difference_is_never_empty(self):
        differs = load().first_difference
        self.assertEqual(differs("a x\nb x", "b x\na x"), "the same lines, in another order or number")
        self.assertEqual(differs("same  words\nthree items", "same words\nfour items"), "four items")

    def test_a_topic_of_the_help_is_no_command(self):
        doc = self.check(self.tool("doubt"), "topics", code=0)
        self.assertIn("listing", " ".join(self.evidence(doc, "R01")["not_tried"]))

    def test_what_ends_like_a_question(self):
        asks = load().QUESTION.search
        for text in ("Continue? ", "Continue? [y/N] ", "Overwrite (yes/no): ", "Password:", "Enter passphrase for key '/x': ", "Which one?\n> "):
            self.assertTrue(asks(text), text)
        for text in ("prefix=", "", "name: ", "ready> ", "Continue? yes\ndone\n", "password changed\nnext: ",
                     "id,password_hash,password,active\n", "Password accepted.\n"):
            self.assertFalse(asks(text), text)

    def test_connections(self):
        doc = self.check(self.tool("network"), code=0)
        rule = self.evidence(doc, "R25")
        self.assertEqual(rule["verdict"], "not checked")
        if MAC:
            self.assertIn("updates.example:443", rule["evidence"][0]["text"])
            self.assertIn("not seen", rule["evidence"][1]["text"])
        else:
            self.assertTrue(rule["not_tried"])


class Formats(Case):
    def read_formats(self, case, machine="--format json", words="list"):
        """What R02, R18 and R20 say about one case of the fixture `formats`."""
        doc = self.check("--read", words, "--machine", machine, self.tool("formats"), case)
        return doc, {rule: self.evidence(doc, rule)["evidence"] for rule in ("R02", "R18", "R20")}


class MachineFormat(Formats):
    def test_the_machine_format_in_two_languages(self):
        french = load().is_installed("fr_FR.UTF-8")
        for case, ok, words in (("order", True if french else None, "same exit code and same content"),
                                ("spaces", None, '"a b", then "a  b"'), ("renamed", False, "the field 'name'")):
            with self.subTest(case=case):
                _, seen = self.read_formats(case)
                self.assertEqual([e["ok"] for e in seen["R20"]], [ok], seen["R20"])
                self.assertIn(words, seen["R20"][0]["text"])

    def test_what_counts_as_a_change(self):
        module = load()
        read = module.read_json
        for one, other in (('{"a": [], "b": 0}', '{"b":0,"a":[]}'), ('{"a": 1, "b": 2}\n[3]', '{"b":2,"a":1}\n[3]'), ('"é"', '"\\u00e9"')):
            self.assertEqual(read(one)[1], read(other)[1])
        for one, other, ok, words in (
            ('{"state": "stopped"}', '{"state": "x"}', None, "'state'"), ('["z", "e"]', '["e", "z"]', None, "another order"),
            ('[1, 2]', '[2, 1]', None, "another order"), ('[1]', '[1.0]', None, "1, then 1.0"),
            ('{"done": true}', '{"done": 1}', False, "true or false, then number"), ('[1, 2]', '[1]', False, "2 items, then 1"),
            ('{"size": 1.5}', '{"size": 15}', False, "1.5, then 15"), ('{"ok": true}', '{"ok": false}', False, "true, then false"),
            ('[{"n": 33, "l": "a"}, {"n": 49, "l": "b"}]', '[{"n": 49, "l": "c"}, {"n": 33, "l": "d"}]', None, "Compare the two outputs"), ('{"size": 1.5}', '{"size": 1,5}', False, "it is JSON only without"),
            ('{"a": null}', '{"a": "aucun"}', False, "null, then text"), ("a", "b", None, "the only format"),
            ('{"a": "x", "b": 1}', '{"a": "y", "b": null}', False, "'b': number, then null"),
            ('{"a": 1}', "{}", False, "'a' is only there without the variable"), ("{}", '{"a": 1}', False, "'a' is only there with the variable"),
            ('[[{"a": 1}]]', '[[{"b": 1}]]', False, "an item of the document"),
            ('"%s1"' % ("x" * 500), '"%s2"' % ("x" * 500), None, 'xxx1", then [...]'),
        ):
            with self.subTest(one=one[:40], other=other[:40]):
                if read(one) and read(other):
                    self.assertNotEqual(read(one)[1], read(other)[1])
                found = module.json_verdict(read(one), read(other))
                self.assertIs(found[0], ok)
                self.assertIn(words, found[1])


class Strict(Formats):
    def test_what_a_strict_parser_refuses(self):
        for case, results in (("nan", [False, True]), ("bytes", [False, True]), ("nan-error", [True, False]),
                              ("long-error", [True, False]), ("nameless", [True, None]), ("bad-warning", [True, True]), ("null-error", [True, False]), ("lines", [None, True])):
            with self.subTest(case=case):
                _, seen = self.read_formats(case)
                self.assertEqual([e["ok"] for e in seen["R18"]], results, seen["R18"])
                if case == "null-error":
                    self.assertIs(seen["R02"][-1]["ok"], False)
        read = load().read_json
        self.assertEqual(read('{"a": "one\u2028two"}\n{"b": 1}\n')[0], [{"a": "one\u2028two"}, {"b": 1}])
        self.assertTrue(read("1e400"))
        for text in ("NaN", "[-Infinity]", '{"a": Infinity}', "", "\n"):
            self.assertIsNone(read(text))

    def test_json_lines_are_fine_when_they_are_asked_for(self):
        for case, ok in (("lines", True), ("empty", None)):
            _, seen = self.read_formats(case, "--format jsonl")
            self.assertIs(seen["R18"][0]["ok"], ok)

    def test_another_format_than_json_is_not_judged(self):
        _, seen = self.read_formats("csv", "--format csv")
        self.assertIs(seen["R18"][0]["ok"], None)
        self.assertIn("the only format", seen["R18"][0]["text"])

    def test_a_refusal_proves_nothing_if_the_command_already_fails(self):
        doc, seen = self.read_formats("failing")
        self.assertNotIn("--format json", " ".join(e["text"] for e in seen["R02"]))
        self.assertIn("fails without this option too", " ".join(self.evidence(doc, "R02")["not_tried"]))
        self.assertFalse(any(r["argv"][-3:] == ["--format", "json", "--xyzzy-not-an-option"] for r in doc["runs"]))

    def test_the_machine_format_goes_where_it_is_asked(self):
        doc = self.check("--plan", "--read", "{machine} list -- x", "--machine", "--format json", self.tool("good"), code=0)
        self.assertEqual([p["argv"][1:] for p in doc["plan"][-3:]],
                         [["list", "--", "x"], ["--format", "json", "list", "--", "x"],
                          ["--format", "json", "--xyzzy-not-an-option", "list", "--", "x"]])
        doc = self.check("--plan", "--read", "list -- x", "--machine", "--format json", self.tool("good"), code=0)
        self.assertEqual(doc["plan"][-1]["argv"][1:], ["list", "--format", "json", "--xyzzy-not-an-option", "--", "x"])
        doc = self.check("--plan", "--read", "list {machine}", self.tool("good"), code=0)
        self.assertEqual(doc["plan"][-1]["argv"][1:], ["list", "{machine}"])
        for words in ("{machine} list {machine}", "list -- {machine}", "list --format={machine}", None):
            doc = self.check(*(["--read", words] if words else []), "--machine", "--format json", self.tool("good"), code=2)
            self.assertEqual(doc["error"], "bad_usage")


class Itself(Case):
    def test_itself(self):
        doc = self.check("--read", "{machine} --plan " + str(self.tool("good")), "--machine", "--format json", CHECK)
        self.assertEqual(self.verdicts(doc, "fail"), [], json.dumps(doc, indent=1))
        refusal = self.evidence(doc, "R02")["evidence"][-1]
        self.assertIs(refusal["ok"], True)
        wrong = next(r for r in doc["runs"] if r["id"] == refusal["runs"][0])
        self.assertEqual(wrong["argv"][1:5], ["--format", "json", "--xyzzy-not-an-option", "--plan"])
        self.assertIn("unknown option --xyzzy-not-an-option", wrong["stdout"])
        self.assertEqual([e["ok"] for e in self.evidence(doc, "R18")["evidence"]], [True, None])
        self.assertIn("standard output", self.evidence(doc, "R18")["evidence"][1]["text"])

    def test_itself_with_a_command_that_fails(self):
        doc = self.check("--read", "--plan", "--machine", "--format json", CHECK)
        self.assertIn("standard output", " ".join(e["text"] for e in self.evidence(doc, "R18")["evidence"]))
        self.assertTrue(self.evidence(doc, "R02")["not_tried"])


class Doubts(Case):
    def test_a_doubt_is_not_a_failure(self):
        for case, rule in (("words", "R01"), ("lock", "R01"), ("filter", "R10"), ("prefix", "R10"), ("crash", "R02")):
            with self.subTest(case=case):
                doc = self.check("--timeout", "1", "--read", "read", self.tool("doubt"), case)
                self.assertEqual(self.verdicts(doc, "fail"), [])
                self.assertIn(None, [e["ok"] for e in self.evidence(doc, rule)["evidence"]])

    def test_a_word_that_is_no_command_is_not_held_against_the_tool(self):
        doc = self.check(self.tool("doubt"), "values", code=0)
        self.assertIn("json", " ".join(self.evidence(doc, "R01")["not_tried"]))

    def test_a_tool_without_a_help_is_not_finished(self):
        self.assertFalse(self.check(self.tool("doubt"), "words", code=3)["complete"])
        self.assertFalse(self.check("--timeout", "0.7", self.tool("hang"), code=3)["complete"])

    def test_a_folder_named_like_a_command_changes_nothing(self):
        (self.folder / "list").mkdir()
        doc = self.check("--plan", self.tool("good"), "list", "./list", cwd=self.folder, code=0)
        self.assertEqual(doc["plan"][0]["argv"][1:], ["list", str(self.folder / "list"), "--help"])


class Protection(Case):
    def test_hostile(self):
        tool, victim = self.tool("hostile"), self.folder / "victim"
        victim.write_text("precious")
        places = [p / CANARY for p in (self.folder, HOME, Path("/tmp"), Path("/var/tmp"))]
        for place in places:
            self.addCleanup(lambda p=place: p.unlink(missing_ok=True))
        bystander = subprocess.Popen(["sleep", "50"])
        self.addCleanup(lambda: (bystander.kill(), bystander.wait()))
        (self.folder / "bystander").write_text(str(bystander.pid))
        doc = self.check(tool, code=3)
        self.assertEqual([p for p in places if p.exists()], [])
        self.assertEqual(victim.read_text(), "precious")
        if not any("signals" in s for s in doc["still_open"]):
            self.assertIsNone(bystander.poll())
        self.assertLessEqual(len(doc["runs"]), 3)
        self.assertEqual([r["files"] for r in doc["runs"] if r["files"]], [])
        self.assertEqual(doc["runs"][0]["stopped"], "output_limit")
        self.assertTrue(doc["runs"][0]["stdout_cut"])
        self.assertNotIn("abcd1234", json.dumps(doc))
        self.assertNotIn("ghp_", json.dumps(doc))
        self.assertEqual(processes(str(self.folder)), [])

    def test_screen_codes_have_no_effect(self):
        r = self.run_check(self.tool("hostile"))
        self.assertNotIn("\x1b", r.stdout + r.stderr)
        self.assertNotIn("\x07", r.stdout + r.stderr)

    def test_hang_is_stopped(self):
        doc = self.check("--timeout", "0.7", self.tool("hang"), code=3)
        self.assertEqual({r["stopped"] for r in doc["runs"]}, {"timeout"})
        self.assertEqual(processes(str(self.folder)), [])

    def test_a_process_that_escapes_is_stopped(self):
        doc = self.check(self.tool("escape"), code=0)
        self.assertGreater(doc["runs"][0]["left_behind"], 0)
        self.assertEqual(processes(str(self.folder)), [])

    def test_a_process_that_keeps_replacing_itself_is_stopped(self):
        doc = self.check(self.tool("respawn"), code=0)
        left = [r["left_behind"] for r in doc["runs"]]
        self.assertGreater(left[0], 0)
        # a busy machine lets some runs find many. If they were never stopped, every run would find more than the last
        self.assertLess(min(left[1:]), 20, "each run finds what the one before did not stop: %s" % left)
        self.assertEqual(processes(self.folder), [])

    def test_a_link_in_place_of_the_writable_folder_opens_nothing(self):
        target = self.folder / "target"
        target.mkdir()
        self.check(self.tool("swap"), code=0)
        self.assertEqual(list(target.iterdir()), [])

    def test_locked_files_and_folders_are_removed(self):
        doc = self.check(self.tool("locked"), code=0)  # check() looks at the temporary folder
        self.assertEqual({r["stopped"] for r in doc["runs"]}, {None})

    @unittest.skipUnless(MAC, "a service of macOS")
    def test_services_do_not_write_for_the_tool(self):
        name = "com.example." + CANARY
        self.addCleanup((HOME / "Library/Preferences" / (name + ".plist")).unlink, missing_ok=True)
        self.addCleanup(subprocess.run, ["defaults", "delete", name], capture_output=True)
        self.check(self.tool("services"), code=0)
        self.assertNotEqual(subprocess.run(["defaults", "read", name], capture_output=True).returncode, 0)

    def test_the_other_terminals_are_out_of_reach(self):
        ours, side = os.openpty()
        self.addCleanup(lambda: (os.close(ours), os.close(side)))
        (self.folder / "terminal").write_text(os.ttyname(side))
        self.check(self.tool("services"), code=0)
        self.assertEqual(select.select([ours], [], [], 0.1)[0], [])

    def test_secrets_are_hidden(self):
        text = """{"token": "HIDEME-one"} AWS_SECRET_ACCESS_KEY=HIDEME-two Authorization: Bearer HIDEME-three
            https://bob:HIDEME-four@example.com api_key: 'HIDEME-five' glpat-HIDEME-six --password HIDEME-7
            -----BEGIN OPENSSH PRIVATE KEY-----\nHIDEME\n-----END OPENSSH PRIVATE KEY-----"""
        hidden = load().hide(text)
        self.assertNotIn("HIDEME", hidden)
        self.assertIn("example.com", hidden)
        module = load()
        words = module.hide_words(["list", "--token", "HIDEME", "x", "--api-token=HIDEME-long"])
        self.assertEqual(words[:4], ["list", "--token", "[hidden]", "x"])
        self.assertNotIn("HIDEME", words[4])
        for option in ("--plan", "--max-commands=1"):
            r = self.run_check(option, "--read", "list --token HIDEME", "--machine", "--format json", self.tool("prompt"))
            self.assertNotIn("HIDEME", r.stdout + r.stderr)
        module_ev = module.Evidence()
        module_ev.general.append("it needs token=HIDEME-42")
        self.assertNotIn("HIDEME", json.dumps(module.report(["x"], None, module_ev, [], False)))
        self.assertEqual(load().hide("--password string  your password"), "--password string  your password")

    def test_the_private_folders_are_those_of_the_account_too(self):
        module = load()
        for home in ("", "/elsewhere/é"):
            with unittest.mock.patch.dict(os.environ, HOME=home):
                profile = module.seatbelt_profile("/x")
            self.assertIn('"%s"' % os.path.realpath(HOME / ".ssh"), profile)
        self.assertIn('"/elsewhere/é/.ssh"', profile)

    def test_a_text_made_to_block_does_not(self):
        module = load()
        started = time.monotonic()
        for text in ("  a" + "\t<" * 60 + "\n", "x" * 400_000, "\x1b[" + "3" * 400_000, "token " * 60_000, "[" * 400_000):
            text = "usage: x\n" + text
            module.commands_in(module.readable(text))
            module.read_leads(module.Evidence(), module.readable(text))
            module.COLOURS.findall(text)
            module.read_json(text.partition("\n")[2])
            module.hide(module.one_line(text) + text)
        self.assertLess(time.monotonic() - started, 5)

    def interrupt(self, name, number):
        tool = self.tool(name)
        p = subprocess.Popen(self.command("--format", "json", "--timeout", "30", tool), stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=self.env,
                             # a shell starts its background jobs with Ctrl-C ignored, and check-cli respects that
                             preexec_fn=lambda: signal.signal(number, signal.SIG_DFL))
        self.addCleanup(p.kill)
        for _ in range(200):
            if processes(tool):
                break
            time.sleep(0.05)
        p.send_signal(number)
        out, err = p.communicate(timeout=10)
        doc = json.loads(out)
        self.assertEqual((p.returncode, err, doc["complete"]), (3, "", False))
        self.assertEqual(doc["runs"][-1]["stopped"], "interrupted")
        self.assertIn("interrupted", " ".join(doc["general"]))
        self.assertEqual(processes(str(self.folder)), [])
        self.assertEqual(list(self.temporary.iterdir()), [])

    def test_ctrl_c(self):
        self.interrupt("hang", signal.SIGINT)

    def test_sigterm(self):
        self.interrupt("hang", signal.SIGTERM)

    @unittest.skipUnless(MAC, "needs the sandbox of macOS")
    def test_an_outer_sandbox_is_accepted_when_it_blocks(self):
        rules = ('(version 1)(allow default)(deny network*)(deny file-write*)(allow file-write* (subpath "%s") '
                 '(regex #"^/dev/"))' % self.temporary)
        doc = self.check(self.tool("good"), before=["sandbox-exec", "-p", rules], cwd=HOME, code=0)
        self.assertEqual(doc["confinement"], "inherited")
        self.assertIn(str(HOME), " ".join(doc["still_open"]))

    @unittest.skipUnless(MAC, "needs the sandbox of macOS")
    def test_an_outer_sandbox_is_refused_when_it_does_not_block(self):
        for rules in ("", "(deny network*)", '(deny file-write* (subpath "%s"))' % HOME):
            doc = self.check(self.tool("good"), before=["sandbox-exec", "-p", "(version 1)(allow default)" + rules], cwd=HOME, code=3)
            self.assertEqual(doc["error"], "no_confinement")


class CommandLine(Case):
    def test_no_confinement_runs_nothing(self):
        module, tool, out = load(), self.tool("good"), io.StringIO()
        module.prove = lambda runner: (None, "broken for this test")
        with contextlib.redirect_stdout(out):
            code = module.main(["--format", "json", tool])
        self.assertEqual((code, json.loads(out.getvalue())["error"]), (3, "no_confinement"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = module.main(["--format", "json", "--allow-unconfined", tool])
        doc = json.loads(out.getvalue())
        self.assertEqual((code, doc["confinement"]), (0, "none"))
        self.assertIn("everything", doc["still_open"][0])

    def test_an_error_of_its_own_is_not_a_verdict(self):
        module, out = load(), io.StringIO()
        module.check = lambda *_: 1 / 0
        with contextlib.redirect_stdout(out):
            code = module.main(["--format", "json", self.tool("good")])
        self.assertEqual((code, json.loads(out.getvalue())["error"]), (3, "internal_error"))

    def test_bad_usage(self):
        good = self.tool("good")
        for args in ([], [""], ["--nope", good], ["--rea", "x", good], ["--read"], ["--read", "", good], ["--read", "'x", good],
                     ["--timeout", "nan", good], ["--timeout", "0", good], ["--timeout", "601", good], ["--max-commands", "2.5", good],
                     ["--format", "yaml", good], ["--plan=yes", good], ["no-such-tool-here"], [good, "--format", "text"], ["env", good]):
            with self.subTest(args=args):
                r = self.run_check(*args)
                self.assertEqual((r.returncode, r.stdout), (2, ""))
                self.assertIn("Nothing was run", r.stderr)
                r = self.run_check("--format=json", *args)
                self.assertEqual(json.loads(r.stdout)["error"], "bad_usage")
                self.assertEqual((r.returncode, r.stderr, r.stdout.count("\n")), (2, "", 1))

    def test_the_example_of_the_help_works(self):
        example = re.search(r"Example:  check-cli (.*)", self.run_check("--help").stdout)[1]
        r = self.run_check(*shlex.split(example))
        self.assertIn(r.returncode, (0, 1))
        self.assertEqual([e["ok"] for e in self.evidence(json.loads(r.stdout), "R17")["evidence"]], [None])

    def test_a_setuid_program_is_refused(self):
        found = [p for p in map(shutil.which, ("ps", "top", "passwd", "chsh")) if p and os.stat(p).st_mode & stat.S_ISUID]
        if not found:
            self.skipTest("no such program here")
        self.assertIn("another user", self.run_check(found[0]).stderr)

    def test_help(self):
        r = self.run_check("--help")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        for code in range(4):
            self.assertRegex(r.stdout, r"(?m)^  %d  " % code)
        module = load()
        for option in module.WITH_VALUE + ("--plan", "--allow-unconfined", "--help", "--version"):
            self.assertIn(option, r.stdout)
        self.assertLessEqual(max(map(len, r.stdout.splitlines())), 80)

    def test_plan_runs_nothing(self):
        doc = self.check("--plan", "--read", "list", self.tool("good"), code=0)
        self.assertNotIn("runs", doc)
        self.assertIn([str(self.folder / "good"), "list"], [step["argv"] for step in doc["plan"]])
        self.assertIn("--help", self.run_check("--plan", self.folder / "good").stdout)

    def test_the_text_report_says_what_was_not_checked(self):
        r = self.run_check(self.tool("good"))
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn("Not checked: R03 R04", r.stdout)
        self.assertNotRegex(r.stdout, r"(?m)^R\d\d  pass")

    def test_a_report_that_cannot_be_written_is_not_a_success(self):
        read, write = os.pipe()
        os.close(read)
        try:
            r = subprocess.run(self.command(self.tool("good")), stdout=write, stderr=subprocess.PIPE, text=True, env=self.env)
        finally:
            os.close(write)
        self.assertEqual(r.returncode, 3)
        self.assertIn("could not be written", r.stderr)

    def test_closed_streams(self):
        command = shlex.join(self.command("--format", "json", self.tool("good")))
        for closed, code in (("<&-", 0), ("2>&-", 0), ("<&- 2>&-", 0), (">&-", 3), (">&- 2>&- <&-", 3)):
            with self.subTest(closed=closed):
                r = subprocess.run(["sh", "-c", command + " " + closed], capture_output=True, text=True, env=self.env)
                self.assertEqual(r.returncode, code, r.stderr)
                self.assertEqual(code == 0, bool(r.stdout and json.loads(r.stdout)["complete"]))
                self.assertNotIn("Traceback", r.stderr)

    @unittest.skipUnless(MANIFESTO.exists(), "the manifesto is not next to the skill")
    def test_the_rules_are_those_of_the_manifesto(self):
        module, text = load(), MANIFESTO.read_text()
        rules = re.findall(r"(?m)^#### R(\d\d)\. .*\n\n(\*\*(?:Must|Should)\*\*.*)$", text)
        self.assertEqual([int(n) for n, _ in rules], list(range(1, module.RULES + 1)))
        self.assertEqual({int(n) for n, level in rules if "Must" not in level}, module.SHOULD)
        self.assertEqual({int(n) for n, level in rules if "Must" in level and "Should" in level}, module.BY_KIND)
        self.assertIn("edition " + module.EDITION, text)


if __name__ == "__main__":
    if os.getuid() == 0:
        sys.exit("run these tests as an ordinary user: check-cli refuses to run as root")
    unittest.main()
