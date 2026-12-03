"""Folder-local photographer corrections, stored separately from predictions and picks."""
from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3


class SubjectFeedback:
    def __init__(self, db_path, folder):
        self.db_path = Path(db_path)
        self.folder = os.path.normcase(str(Path(folder).resolve()))
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS subject_feedback (
                folder TEXT NOT NULL, group_id TEXT NOT NULL, name TEXT,
                members TEXT NOT NULL, excluded TEXT NOT NULL,
                PRIMARY KEY(folder, group_id))""")

    def has_changes(self):
        with closing(sqlite3.connect(self.db_path)) as conn:
            return conn.execute("SELECT 1 FROM subject_feedback WHERE folder=? LIMIT 1", (self.folder,)).fetchone() is not None

    def _records(self, conn):
        rows = conn.execute("SELECT group_id, name, members, excluded FROM subject_feedback WHERE folder=?",
                            (self.folder,))
        return {key: (name, set(json.loads(members)), set(json.loads(excluded)))
                for key, name, members, excluded in rows}

    @staticmethod
    def _match(key, members, records):
        if not key.startswith("similar-"):
            return key if key in records else None
        # The ID is based on a single frame, which can move into a new group.
        # Prefer the same membership, then a unique majority in both groups.
        matches = []
        for other, (_, anchors, _) in records.items():
            if not other.startswith("similar-"):
                continue
            if anchors == members:
                return other
            if 2 * len(anchors & members) > max(len(anchors), len(members)):
                matches.append(other)
        return matches[0] if len(matches) == 1 else None

    def apply_groups(self, groups):
        with closing(sqlite3.connect(self.db_path)) as conn:
            records = self._records(conn)
        changes = {}
        for key, paths in groups.items():
            if key not in records and not key.startswith("similar-"):
                continue
            members = {os.path.normcase(str(p)): Path(p) for p in paths}
            matched = self._match(key, members.keys(), records)
            if matched is not None:
                name, _, excluded = records[matched]
                changes[key] = (name, {members[p] for p in members.keys() & excluded})
        return changes

    def for_group(self, group_id, member_paths):
        return self.apply_groups({group_id: member_paths}).get(group_id, (None, set()))

    def rename(self, group_id, member_paths, name):
        name = name.strip()
        if not name:
            raise ValueError("组名不能为空")
        self._write(group_id, member_paths, name=name)

    def exclude(self, group_id, member_paths, selected_paths):
        self._write(group_id, member_paths, remove=selected_paths)

    def _write(self, group_id, paths, *, name=None, remove=()):
        members = {os.path.normcase(str(p)) for p in paths}
        additions = {os.path.normcase(str(p)) for p in remove}
        if not additions <= members:
            raise ValueError("只能移出本组中的照片")
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            records = self._records(conn)
            key = self._match(group_id, members, records)
            if key is None:
                key = group_id
                if key in records:
                    suffix = sha256(json.dumps(sorted(members)).encode()).hexdigest()
                    key = f"{group_id}/{suffix}"
            old_name, _, excluded = records.get(key, (None, set(), set()))
            anchors = sorted(members) if group_id.startswith("similar-") else []
            conn.execute("INSERT OR REPLACE INTO subject_feedback VALUES(?,?,?,?,?)",
                         (self.folder, key, name or old_name, json.dumps(anchors), json.dumps(sorted(excluded | additions))))
