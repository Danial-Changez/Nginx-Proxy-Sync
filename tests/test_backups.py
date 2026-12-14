"""Start-up backup pruning on a temporary folder."""

from nginx_proxy_sync import __main__ as entry


def test_prune_keeps_the_newest_backups_and_latest(tmp_path, monkeypatch):
    monkeypatch.setattr(entry, "BACKUP_DIR", str(tmp_path))
    for i in range(15):
        (tmp_path / f"npm-backup-{1_700_000_000 + i}.json").touch()
    (tmp_path / "npm-backup-latest.json").touch()
    (tmp_path / "notes.txt").touch()

    entry._prune_backups()

    assert {path.name for path in tmp_path.iterdir()} == {
        *(f"npm-backup-{1_700_000_000 + i}.json" for i in range(5, 15)),
        "npm-backup-latest.json",
        "notes.txt",
    }
