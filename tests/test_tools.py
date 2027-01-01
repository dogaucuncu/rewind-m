"""Unit tests for what ties a measurement to the firmware and the files it names.

A tool that measures the wrong binary does not fail. It prints a rate that looks
like any other, which is how a 512-byte-buffer build once ended up inside a
campaign's numbers. So the tests here are about the cases that used to pass
quietly: a firmware replaced mid-run, two runs in one directory, a path Renode
cannot read, a platform that fetches part of itself from somebody's server.

Needs no Renode. The build tests are skipped where there is no ARM compiler.

    python tests/test_tools.py
"""

import argparse
import ast
import contextlib
import io
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

TOOLS = pathlib.Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS))

import campaign  # noqa: E402
import gen_run  # noqa: E402
import replay  # noqa: E402
import workdir  # noqa: E402


class TempDirTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()
        self.work = self.tmp / "work"


class SnapshotTests(TempDirTests):
    def setUp(self):
        super().setUp()
        self.default_elf = self.tmp / "build" / "rewind-m.elf"
        self.default_elf.parent.mkdir()
        self.default_elf.write_bytes(b"the firmware under test")
        patch = unittest.mock.patch.object(workdir, "DEFAULT_ELF", self.default_elf)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_rebuild_does_not_change_what_is_being_measured(self):
        elf = workdir.snapshot(self.work)
        self.default_elf.write_bytes(b"somebody ran make")
        self.assertEqual(elf.read_bytes(), b"the firmware under test")
        self.assertIn(self.work, elf.parents)

    def test_each_run_measures_the_build_as_it_is_when_it_starts(self):
        workdir.snapshot(self.work)
        self.default_elf.write_bytes(b"the next version")
        self.assertEqual(
            workdir.snapshot(self.work).read_bytes(), b"the next version"
        )

    def test_says_how_to_build_when_nothing_is_built(self):
        self.default_elf.unlink()
        with self.assertRaisesRegex(SystemExit, "make -C firmware"):
            workdir.snapshot(self.work)


class ClaimTests(TempDirTests):
    def test_a_second_run_in_the_same_directory_is_refused(self):
        with workdir.claim(self.work):
            with self.assertRaisesRegex(SystemExit, "--work"):
                with workdir.claim(self.work):
                    self.fail("two runs were let into one directory")

    def test_another_directory_is_free(self):
        with workdir.claim(self.work), workdir.claim(self.tmp / "other"):
            pass

    def test_the_directory_is_free_again_afterwards(self):
        with workdir.claim(self.work):
            pass
        with workdir.claim(self.work):
            pass

    def test_a_killed_run_leaves_nothing_to_clean_up(self):
        holder = subprocess.Popen(
            [sys.executable, "-c",
             "import pathlib, sys, time, workdir\n"
             "with workdir.claim(pathlib.Path(sys.argv[1])):\n"
             "    print('held', flush=True)\n"
             "    time.sleep(60)\n",
             str(self.work)],
            cwd=TOOLS, stdout=subprocess.PIPE, text=True,
        )
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        with self.assertRaises(SystemExit):
            with workdir.claim(self.work):
                pass

        holder.kill()
        holder.wait()
        with workdir.claim(self.work):
            pass


@unittest.skipUnless(shutil.which("arm-none-eabi-gcc") and shutil.which("make"),
                     "needs the ARM toolchain")
class BuildTests(TempDirTests):
    @staticmethod
    def image(elf: pathlib.Path) -> bytes:
        # The bare image: an ELF also carries debug information, which differs
        # between two builds of the same code.
        return elf.with_suffix(".bin").read_bytes()

    def test_variants_stay_out_of_the_default_build(self):
        default = workdir.DEFAULT_ELF.parent

        def listing():
            return sorted(
                (p.name, p.stat().st_mtime_ns) for p in default.glob("*")
            )

        before = listing()
        elf = workdir.build(self.work, "-DTRACE_CAPACITY=512u")
        self.assertIn(self.work, elf.parents)
        self.assertEqual(listing(), before)

    def test_a_variant_is_not_mixed_with_the_one_built_before_it(self):
        reference = self.image(workdir.build(self.tmp / "reference", ""))
        baseline = self.image(workdir.build(self.work, "-DCONTROL_WORK=0"))
        # 4096 is the default, so this has to come out as the default firmware.
        rebuilt = self.image(workdir.build(self.work, "-DCONTROL_WORK=4096"))
        self.assertNotEqual(baseline, reference)
        self.assertEqual(rebuilt, reference)

    def test_reports_a_build_that_fails(self):
        with self.assertRaisesRegex(SystemExit, "must hold at least two records"):
            workdir.build(self.work, "-DTRACE_CAPACITY=8u")

    def test_changing_a_header_rebuilds_the_firmware(self):
        firmware = self.tmp / "firmware"
        shutil.copytree(
            workdir.FIRMWARE, firmware, ignore=shutil.ignore_patterns("build")
        )

        def make() -> bytes:
            subprocess.run(["make", "-C", str(firmware)], check=True,
                           capture_output=True)
            return (firmware / "build" / "rewind-m.bin").read_bytes()

        before = make()
        header = firmware / "src" / "recorder.h"
        text = header.read_text(encoding="utf-8")
        self.assertEqual(text.count("16384u"), 1)
        header.write_text(text.replace("16384u", "8192u"), encoding="utf-8")
        self.assertNotEqual(make(), before)


class GeneratedScriptTests(TempDirTests):
    def setUp(self):
        super().setUp()
        if any(char.isspace() for char in str(self.tmp)):
            # %TEMP% below a Windows user name that has a space in it.
            self.skipTest(f"every path below {self.tmp} would be refused")

    def recording(self, **overrides) -> str:
        args = {
            "seed": 1,
            "out_dir": self.work,
            "uart_out": self.work / "uart.txt",
            "elf": self.work / "rewind-m.elf",
            "oracle_out": self.work / "oracle.trace",
        }
        args.update(overrides)
        return gen_run.generate_resc(**args).read_text(encoding="utf-8")

    def replaying(self, **overrides) -> str:
        args = {
            "tag": "1",
            "out_dir": self.work,
            "uart_out": self.work / "uart.txt",
            "elf": self.work / "rewind-m.elf",
            "sensor_values": [1, 2],
            "jitter_values": [3],
            "exhausted_log": self.work / "overrun.log",
        }
        args.update(overrides)
        return gen_run.generate_replay_resc(**args).read_text(encoding="utf-8")

    def test_loads_the_firmware_it_was_given(self):
        elf = self.tmp / "mine.elf"
        for script in (self.recording(elf=elf), self.replaying(elf=elf)):
            self.assertIn(f"sysbus LoadELF @{elf.as_posix()}\n", script)

    def test_the_firmware_has_to_be_named(self):
        """A default here is how runs came to measure another tool's build."""
        with self.assertRaises(TypeError):
            gen_run.generate_resc(1, self.work, self.work / "uart.txt")
        with self.assertRaises(TypeError):
            gen_run.generate_replay_resc(
                "1", self.work, self.work / "uart.txt", sensor_values=[],
                jitter_values=[], exhausted_log=self.work / "overrun.log",
            )

    def test_refuses_a_path_renode_cannot_read(self):
        """Each of these was tried in a folder name: the run produced nothing."""
        chars = [" ", "\u00a0", ";", "'"]
        if os.name != "nt":  # Windows allows neither in a name to begin with
            chars += ["\t", '"']
        for char in chars:
            bad = self.tmp / f"my{char}project"
            for generate in (self.recording, self.replaying):
                for argument in ("out_dir", "uart_out", "elf"):
                    with self.subTest(char=char, generate=generate.__name__,
                                      argument=argument):
                        with self.assertRaises(SystemExit) as refused:
                            generate(**{argument: bad})
                        self.assertIn(repr(char), str(refused.exception))
                        self.assertIn(bad.as_posix(), str(refused.exception))

    def test_accepts_a_folder_named_in_any_alphabet(self):
        folder = self.tmp / "doğa-çalışma-測試"
        self.recording(out_dir=folder, uart_out=folder / "uart.txt",
                       elf=folder / "rewind-m.elf",
                       oracle_out=folder / "oracle.trace")
        self.replaying(out_dir=folder, uart_out=folder / "uart.txt",
                       elf=folder / "rewind-m.elf",
                       exhausted_log=folder / "overrun.log")
        # The peripheral has to stay ASCII and still name the same file.
        script = (folder / "replay_sensor_1.py").read_text(encoding="ascii")
        line = next(l for l in script.splitlines()
                    if l.startswith("EXHAUSTED_LOG = "))
        self.assertEqual(ast.literal_eval(line.partition(" = ")[2]),
                         (folder / "overrun.log").as_posix())

    def test_no_platform_downloads_anything(self):
        """The stock board fetches a file in its init block, so replacing that
        block is what keeps a run off the network. `init add:` would keep it."""
        self.recording()
        self.replaying()
        for name in ("rewind_1.repl", "replay_1.repl"):
            platform = (self.work / name).read_text(encoding="utf-8")
            with self.subTest(platform=name):
                self.assertEqual(platform.count("\nsysbus:\n    init:\n"), 1)
                code = [line for line in platform.splitlines()
                        if not line.lstrip().startswith("//")]
                self.assertNotIn("ApplySVD", "\n".join(code))
                self.assertNotIn("://", "\n".join(code))


class CampaignTests(TempDirTests):
    def test_ctrl_c_does_not_run_the_seeds_still_waiting(self):
        """It used to: leaving the thread pool waited for the whole queue."""
        started = []

        def run_one(renode, elf, seed, work, run_for):
            started.append(seed)
            time.sleep(0.02)
            raise KeyboardInterrupt

        args = argparse.Namespace(jobs=1, work=self.work, run_for="0.2")
        with unittest.mock.patch.object(campaign, "run_one", run_one):
            with self.assertRaises(KeyboardInterrupt):
                campaign.run_seeds("renode", self.tmp / "x.elf",
                                   list(range(50)), args)
        self.assertLess(len(started), 5)


class ReplayVerdictTests(TempDirTests):
    """A recording without the fault and a replay that went its own way are two
    problems. The first used to be reported as the second, which sends the reader
    to look for a bug in the trace when all that changed is the compiler."""

    def replay_one(self, recorded_torn, replayed_torn):
        def result(torn):
            return {"ticks": 200, "torn": torn, "checksum": "0x1", "outcome": "RUN"}

        argv = ["replay.py", "--seeds", "6", "--require-torn", "--work", str(self.work)]
        stderr = io.StringIO()
        with (
            unittest.mock.patch.multiple(
                replay,
                find_renode=lambda _: "renode",
                record=lambda *_: {"events": [], "result": result(recorded_torn)},
                replay=lambda *_: {"events": [], "result": result(replayed_torn),
                                   "truncated": False, "overrun": ""},
            ),
            unittest.mock.patch.object(workdir, "snapshot", lambda work: work / "x.elf"),
            unittest.mock.patch.object(sys, "argv", argv),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(stderr),
        ):
            return replay.main(), stderr.getvalue()

    def test_a_clean_recording_points_to_the_compiler(self):
        status, message = self.replay_one(0, 0)
        self.assertEqual(status, 1)
        self.assertIn("campaign.py", message)
        self.assertNotIn("did not reproduce", message)

    def test_a_different_replay_points_to_the_trace(self):
        status, message = self.replay_one(1, 2)
        self.assertEqual(status, 1)
        self.assertIn("did not reproduce", message)
        self.assertNotIn("campaign.py", message)

    def test_a_reproduced_fault_passes(self):
        self.assertEqual(self.replay_one(1, 1), (0, ""))


if __name__ == "__main__":
    unittest.main()
