"""Preferences for approved applications only. Each application keeps its own existing SQLite graph."""

from contextlib import closing
from dataclasses import dataclass
import ntpath
from pathlib import Path
import re
import sqlite3

from .settings import read_setting

MAX_APPS = 64
KEY = re.compile("[0-9a-f]{64}")


def display_name(name):
    return "".join(ch for ch in ntpath.basename(name) if ch.isprintable()).strip()[:96]


def application_label(row):
    key = row["app_id"][:8]
    return f"{row['name']} · {key}" if row["name"] else key


@dataclass(frozen=True)
class Permission:
    app_id: str
    name: str
    enabled: bool
    check_headings: bool = False


@dataclass(frozen=True)
class Selection:
    entries: tuple[Permission, ...] = ()
    selected: str = ""
    paused: bool = False
    revision: int = 0

    def validate(self):
        if (type(self.revision) is not int or self.revision < 0 or type(self.paused) is not bool or
                not isinstance(self.selected, str) or any(not isinstance(p.app_id, str) or
                not isinstance(p.name, str) or type(p.enabled) is not bool or
                type(p.check_headings) is not bool for p in self.entries)):
            raise ValueError("invalid_learning_list")
        keys = {p.app_id for p in self.entries}
        if (len(keys) != len(self.entries) or any(not KEY.fullmatch(k) for k in keys)
                or (self.selected not in keys if keys else bool(self.selected))
                or any(p.name != display_name(p.name) for p in self.entries)):
            raise ValueError("invalid_learning_list")
        if len(keys) > MAX_APPS:
            raise ValueError("learning_list_full")


class MapCatalog:
    """A short optimistic transaction prevents a stale launcher from overwriting another launcher."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.path = self.directory / "learning-index.sqlite3"

    def _connect(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(self.path, timeout=.4, isolation_level=None)

    @staticmethod
    def _preferences(db):
        if db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise ValueError("unsupported_learning_list")
        rows = db.execute("SELECT selected,paused,revision FROM preferences LIMIT 2").fetchall()
        if (len(rows) != 1 or rows[0][1] not in (0, 1) or
                type(rows[0][2]) is not int or rows[0][2] < 1):
            raise ValueError("invalid_learning_list")
        return rows[0]

    def load(self):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise ValueError("unsupported_learning_list")
            if version == 0:
                db.execute("CREATE TABLE preferences (selected TEXT NOT NULL, paused INTEGER NOT NULL, revision INTEGER NOT NULL)")
                db.execute("CREATE TABLE applications (app_id TEXT PRIMARY KEY, name TEXT NOT NULL, enabled INTEGER NOT NULL)")
                prior = read_setting("map-application")
                enabled = bool(KEY.fullmatch(prior))
                if not enabled:
                    prior = read_setting("map-paused")
                    if not KEY.fullmatch(prior) or not (self.directory / (prior + ".sqlite3")).is_file():
                        prior = ""
                if prior:
                    db.execute("INSERT INTO applications VALUES (?,?,?)", (prior, "", int(enabled)))
                db.execute("INSERT INTO preferences VALUES (?,0,1)", (prior,))
                db.execute("PRAGMA user_version=1")
            selected, paused, revision = self._preferences(db)
            # Keep the old three-column table intact. An older build saving the list
            # changes its revision and thereby invalidates every optional comparison.
            db.execute("""CREATE TABLE IF NOT EXISTS heading_preferences (
                app_id TEXT PRIMARY KEY, revision INTEGER NOT NULL)""")
            approved = {r[0] for r in db.execute(
                "SELECT app_id FROM heading_preferences WHERE revision=? LIMIT ?", (revision, MAX_APPS))}
            rows = db.execute("SELECT app_id,name,enabled FROM applications ORDER BY rowid LIMIT ?", (MAX_APPS + 1,))
            entries = []
            for key, name, enabled in rows:
                if enabled not in (0, 1):
                    raise ValueError("invalid_learning_list")
                entries.append(Permission(key, name, bool(enabled), key in approved))
            result = Selection(tuple(entries), selected, paused != 0, revision)
            result.validate()
            return result

    def revision(self):
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.3)) as db:
            return self._preferences(db)[2]

    def save(self, desired):
        desired.validate()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._preferences(db)
            changed = db.execute("UPDATE preferences SET selected=?,paused=?,revision=revision+1 WHERE revision=?",
                                 (desired.selected, int(desired.paused), desired.revision))
            if not changed.rowcount:
                raise ValueError("learning_list_changed")
            db.execute("DELETE FROM applications")
            db.executemany("INSERT INTO applications VALUES (?,?,?)",
                           [(p.app_id, p.name, int(p.enabled)) for p in desired.entries])
            db.execute("DELETE FROM heading_preferences")
            db.executemany("INSERT INTO heading_preferences VALUES (?,?)",
                           [(p.app_id, desired.revision+1) for p in desired.entries if p.check_headings])
        return desired.revision + 1
