"""Jobs on another computer: same files in, same files out, and never a wrong or stale answer when something breaks."""

from __future__ import annotations

import io
from pathlib import Path
import shutil
import subprocess
import tarfile
import time

import pytest

from env_core import backends, cli, machines


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("VERIMENT_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("VERIMENT_RUN_ON", raising=False)
    monkeypatch.setattr(machines, "_seen", {})
    return tmp_path / "home"


def _config(home: Path, text: str) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "machines.yaml").write_text(text, encoding="utf-8")


def test_here_unless_a_machine_is_chosen(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert machines.selected() is None
    _config(home, "machines:\n  lab: {ssh: me@lab}\n")
    assert machines.selected() is None
    monkeypatch.setenv("VERIMENT_RUN_ON", "lab")
    assert machines.selected() == {"name": "lab", "ssh": "me@lab"}
    _config(home, "use: lab\nmachines:\n  lab: {ssh: me@lab}\n")
    monkeypatch.setenv("VERIMENT_RUN_ON", "here")
    assert machines.selected() is None
    monkeypatch.setenv("VERIMENT_RUN_ON", "lba")
    with pytest.raises(machines.MachineError, match="no machine called lba"):
        machines.selected()


@pytest.mark.parametrize("text", ["machines: [lab]", "machines: {lab: {}}", "machines: {here: {ssh: x}}", "machines: {lab: {ssh: '-oProxyCommand=calc'}}",
                                  "machines: {lab: {ssh: 'a b'}}", "machines: {'a b': {ssh: x}}", "{", "- x"])
def test_bad_settings_are_an_error_and_not_a_run_here(home: Path, text: str) -> None:
    _config(home, text)
    with pytest.raises(machines.MachineError):
        machines.selected()


def test_a_job_never_falls_back_to_this_computer(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _config(home, "use: lab\nmachines:\n  lab: {ssh: me@lab}\n")
    monkeypatch.setattr(machines, "_quick", lambda *a: (_ for _ in ()).throw(machines.MachineError("lab didn't answer")))
    monkeypatch.setattr(backends.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", ""))
    with pytest.raises(machines.MachineError, match="didn't answer"):
        backends.run_in_docker("true", tmp_path)
    p = backends.probe_backends()["tier2_container"]
    assert not p.available and "didn't answer" in p.detail


@pytest.mark.parametrize("said, why", [("docker=\nlayers=\n", "not installed"), ("docker=permission denied\nlayers=\n", "permission denied"),
                                       ("docker=29.1\nlayers=\n", "copy-image lab"), ("docker=29.1\nlayers=sha256:a \ncores=8\nmemory_kb=\ngpu=\n", "")])
def test_what_is_missing_is_named(monkeypatch: pytest.MonkeyPatch, said: str, why: str) -> None:
    monkeypatch.setattr(machines, "_quick", lambda *a: said)
    ok, text = machines.ready({"name": "lab", "ssh": "lab"})
    assert ok is (not why) and why in text


def _answer(tmp_path: Path, files, everything, rc="0 0", cut: bool = False) -> Path:
    p = tmp_path / "back.tgz"
    with tarfile.open(p, "w:gz") as t:
        meta = [("all", "\0".join(everything)), ("out", "hi"), ("err", ""), ("rc", rc)]
        for name, text in [*files, *(meta[:-1] if cut else meta)]:
            i = tarfile.TarInfo(name)
            i.size = len(text)
            t.addfile(i, io.BytesIO(text.encode()))
    return p


def test_the_folder_ends_up_as_it_is_over_there(tmp_path: Path) -> None:
    f = tmp_path / "job"
    (f / "gone").mkdir(parents=True)
    for n in ("in.txt", "old.json", "gone/x"):
        (f / n).write_text("1")
    (f / "not_sent").write_text("1")
    got = machines._unpack(_answer(tmp_path, [("w/out/new.json", "2"), ("w/in.txt", "3")], ["w/in.txt", "w/out", "w/out/new.json"], "3 0"), f, ["gone", "gone/x", "in.txt", "old.json"])
    assert got == (3, False, "hi", "")
    assert sorted(p.relative_to(f).as_posix() for p in f.rglob("*") if p.is_file()) == ["in.txt", "not_sent", "out/new.json"]
    assert (f / "in.txt").read_text() == "3"


@pytest.mark.parametrize("bad", ["w/../../evil", "/etc/evil", "evil", "w/C:evil", "w/a\\..\\evil"])
def test_files_outside_the_folder_are_refused(tmp_path: Path, bad: str) -> None:
    f = tmp_path / "job"
    f.mkdir()
    (f / "in").write_text("1")
    with pytest.raises(machines.MachineError, match="can't be stored"):
        machines._unpack(_answer(tmp_path, [("w/ok", "2"), (bad, "2")], []), f, ["in"])
    assert [p.name for p in f.iterdir()] == ["in"]


def test_a_cut_short_answer_changes_nothing(tmp_path: Path) -> None:
    f = tmp_path / "job"
    f.mkdir()
    (f / "in").write_text("1")
    with pytest.raises(machines.MachineError, match="cut short"):
        machines._unpack(_answer(tmp_path, [("w/new", "2")], [], cut=True), f, ["in"])
    whole = _answer(tmp_path, [("w/new", "2" * 9000)], [])
    whole.write_bytes(whole.read_bytes()[:-30])
    with pytest.raises(machines.MachineError):
        machines._unpack(whole, f, ["in"])
    assert [p.name for p in f.iterdir()] == ["in"]


def test_command_line(home: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(machines, "ready", lambda m, image="": (True, "fine"))
    monkeypatch.setattr(machines, "describe", lambda m, **k: {"solvers": "abc"})
    monkeypatch.setattr(machines, "_local_solvers", lambda: "abd")
    assert machines.main(["add", "lab", "--ssh", "me@lab"]) == 0 and machines.main(["use", "lab"]) == 0
    assert machines.main([]) == 0
    out = capsys.readouterr().out
    assert "* lab" in out and "answers may differ" in out
    assert machines.main(["use", "other"]) == 1 and machines.main(["add", "x"]) == 1
    assert machines.main(["remove", "lab"]) == 0
    assert machines.load() == {"use": "here", "machines": {}}


def test_on_picks_the_machine_for_one_run(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import argparse

    monkeypatch.setenv("VERIMENT_RUN_ON", "here")
    _config(home, "machines:\n  lab: {ssh: me@lab}\n")
    ap = argparse.ArgumentParser()
    cli._add_on(ap)
    ap.parse_args(["--on", "lab"])
    assert machines.selected()["name"] == "lab"
    with pytest.raises(SystemExit):
        ap.parse_args(["--on", "typo"])


def test_a_check_skipped_while_the_machine_was_off_runs_again(tmp_path: Path) -> None:
    from env_core.registry import SolverRegistry
    from env_core.schema import DesignIR, GradeCard, Status, Tier

    (tmp_path / "system.yaml").write_text("project:\n  id: t\n  name: t\n", encoding="utf-8")
    reg, ran = SolverRegistry(), []

    @reg.register(solver_id="s", check_ids=["a"], tier=Tier.T2_HEAVY_SIM, requires_backend="tier2_container", description="")
    def solve(design, out_dir):
        ran.append(1)
        return [GradeCard("a", "A", "structure", Tier.T2_HEAVY_SIM, Status.SKIPPED if len(ran) == 1 else Status.PASS, "", "s")]

    design = DesignIR.load(tmp_path / "system.yaml")
    got = [reg.run_all(design, tmp_path / "out")[0] for _ in range(3)]
    assert [c.status for c in got] == [Status.SKIPPED, Status.PASS, Status.PASS]
    assert len(ran) == 2 and got[2].cached


# --- For real, through another shell on this computer ---------------------------


@pytest.fixture(scope="module")
def other():
    distro = backends._detect_wsl_distro() if shutil.which("wsl") else None
    if not distro and (shutil.which("wsl") or not shutil.which("bash")):
        pytest.skip("Needs bash and Docker")
    m = {"name": "other", "shell": f"wsl -d {distro} -- bash -s" if distro else "bash -s"}
    ok, why = machines.ready(m)
    if not ok:
        pytest.skip(why)
    return m


def test_real_round_trip(other, tmp_path: Path) -> None:
    (tmp_path / "old result.json").write_text("stale")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "keep.bin").write_bytes(bytes(range(256)) * 4000)
    # cp -p keeps the old date, so the copy looks older than the job
    r = machines.run(other, "rm 'old result.json'; mkdir -p out/empty; cp -p sub/keep.bin out/copy.bin; ln -s copy.bin out/link; echo hi; echo bad >&2; echo \"$A\" >out/a; exit 3",
                     tmp_path, env_vars={"A": "it's $HOME"})
    assert (r.returncode, r.stdout, r.stderr, r.ran_on) == (3, "hi\n", "bad\n", "other")
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")) == ["out", "out/a", "out/copy.bin", "out/empty", "out/link", "sub", "sub/keep.bin"]
    assert (tmp_path / "out" / "a").read_text() == "it's $HOME\n"
    assert (tmp_path / "out" / "copy.bin").read_bytes() == (tmp_path / "out" / "link").read_bytes() == (tmp_path / "sub" / "keep.bin").read_bytes()


def test_real_timeout_stops_the_job(other, tmp_path: Path) -> None:
    t = time.time()
    with pytest.raises(subprocess.TimeoutExpired):
        machines.run(other, "sleep 120", tmp_path, timeout=3, container_name="vm_timeout_test")
    assert time.time() - t < 60
    assert "vm_timeout_test" not in machines._quick(other, "docker ps -a --format '{{.Names}}'; ls -d ~/veriment-* 2>/dev/null; true", 30)


def test_real_fea_gives_the_same_answer(other, home: Path) -> None:
    machines.save({"use": "here", "machines": {"other": other}})
    r = machines.compare(other)
    assert r["same"], r
    assert r["other"]["ran_on"] == "other" and r["here"]["ran_on"] == ""


# --- A machine with the solvers installed and no Docker (`env-machines setup`) -----------------------------------------


@pytest.fixture
def native(tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch):
    """This computer, reached as if it were another one, with a made-up solver installation."""
    if not shutil.which("bash") or not shutil.which("flock"):
        pytest.skip("needs bash and flock")
    opt = tmp_path / "opt"
    (opt / "venv/bin").mkdir(parents=True)
    (opt / "venv/bin/mysolver").write_text("#!/bin/sh\necho solved $1 $EXTRA\n")
    (opt / "venv/bin/mysolver").chmod(0o755)
    (opt / "machine").write_text("solvers=here\nfoam=\n")
    (tmp_path / "docker").write_text("#!/bin/sh\necho no docker here >&2\nexit 1\n")
    (tmp_path / "docker").chmod(0o755)
    for name in ("_NATIVE",):
        monkeypatch.setattr(machines, name, getattr(machines, name).replace("/opt/veriment", str(opt)).replace("at=/workspace;", f"at={tmp_path}/ws;"))
    quick = machines._quick
    monkeypatch.setattr(machines, "_quick", lambda m, s, t: quick(m, s.replace("/opt/veriment", str(opt)), t))
    _config(home, f"use: box\nmachines:\n  box: {{shell: 'env PATH={tmp_path}:/usr/bin:/bin bash -s', folder: {tmp_path}}}\n")
    return tmp_path


def test_solvers_without_docker_run_the_job_and_send_it_back(native: Path) -> None:
    ok, why = machines.ready(machines.get("box"))
    assert ok and "without airflow" in why
    job = native / "job"
    job.mkdir()
    (job / "in.txt").write_text("part 7")
    (job / "old.txt").write_text("x")
    r = machines.run(machines.get("box"), f"cat {native}/ws/in.txt > /dev/null; mysolver $(cut -c6- in.txt) > out.txt; rm old.txt; echo fine; exit 3", job, env_vars={"EXTRA": "a b"})
    assert (r.returncode, r.stdout.strip(), r.ran_on) == (3, "fine", "box")
    assert (job / "out.txt").read_text() == "solved 7 a b\n" and not (job / "old.txt").exists() and (job / "in.txt").read_text() == "part 7"
    assert not list(native.glob("veriment-*")), "nothing is left there"


def test_a_job_without_docker_stops_in_time(native: Path) -> None:
    (native / "j").mkdir()
    with pytest.raises(subprocess.TimeoutExpired):
        machines.run(machines.get("box"), "sleep 30", native / "j", timeout=1)
