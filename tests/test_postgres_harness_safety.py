"""Offline safety gates for the disposable PostgreSQL launcher."""
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import test_attendance_postgres as module


@pytest.mark.parametrize("mismatch", ["directory", "database", "login", "server_pid"])
def test_identity_mismatch_prevents_first_write_and_cleans_owned_cluster(monkeypatch, mismatch):
    class Harness(module.PostgresAttendanceConcurrencyTests):
        pass

    started = datetime(2026, 12, 6, tzinfo=timezone.utc)
    server = MagicMock(pid=4123)
    server.poll.return_value = None
    cursor = MagicMock()
    session = MagicMock()
    session.cursor.return_value.__enter__.return_value = cursor

    def launch(args, **kwargs):
        Path(Harness.cluster).mkdir()
        (Harness.cluster / "postmaster.pid").write_text(
            f"{server.pid}\n{Harness.cluster}\n{int(started.timestamp())}\n{Harness.port}\n"
        )
        database = "wrong" if mismatch == "database" else "postgres"
        login = "wrong" if mismatch == "login" else "l2_attendance_test"
        cursor.fetchone.side_effect = [
            ("127.0.0.1", Harness.port, database, login, login, "18.4", started),
            (str(Harness.cluster.parent / "other") if mismatch == "directory" else str(Harness.cluster),),
            (f"{server.pid + 1}\n{Harness.cluster}\n{int(started.timestamp())}\n{Harness.port}\n",),
        ]
        return server

    run = MagicMock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(module.shutil, "which", lambda _: str(Path("fake-bin") / "initdb"))
    monkeypatch.setattr(module.subprocess, "check_output", lambda *args, **kwargs: "postgres (PostgreSQL) 18.4")
    monkeypatch.setattr(module.subprocess, "run", run)
    monkeypatch.setattr(module.subprocess, "Popen", launch)
    monkeypatch.setattr(module.psycopg, "connect", lambda **kwargs: session)
    with pytest.raises(module.RehearsalIdentityError):
        Harness.setUpClass()

    session.execute.assert_not_called()
    session.close.assert_called_once_with()
    assert all(call.args[0].lstrip().startswith(("SELECT", "SHOW"))
               for call in cursor.execute.call_args_list)
    assert run.call_count == 2
    assert run.call_args.args[0][1:4] == ["-D", str(Harness.cluster), "-m"]
    server.wait.assert_called_once()
    assert not Harness.cluster.parent.exists()
