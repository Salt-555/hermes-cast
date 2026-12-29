"""Cast's small SQLite store and generation request preparation.

All connections are short-lived.  The source database is opened read-only;
Cast never writes to it.  The backend worker is the only process that claims
and submits jobs.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))
from cast_worker import validate_params

PRIMARY_REF_ROLES = ("seed", "front_apose", "face_closeup", "left_apose", "back_apose")
KIND_DEFAULTS = {
    "h3_image": {"width": 2656, "height": 1504, "frames": 1},
    "h3_image_edit": {"width": 0, "height": 0, "frames": 1},
    "h3_video": {"width": 1344, "height": 768, "frames": 124},
}
DEFAULT_SETTINGS = {
    "default_kind": "h3_image",
    "width": 2656,
    "height": 1504,
    "frames": 1,
    "steps": 6,
}


def _now():
    return datetime.now(timezone.utc).isoformat()


def _new_id(prefix):
    return f"{prefix}:{uuid.uuid4().hex}"


def _safe_name(value):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", Path(value).name) or "asset"


class CastStore:
    def __init__(self, data_root, source_db, comfy_root, comfy_input_dir, comfy_output_dir):
        self.data_root = Path(data_root).expanduser().resolve()
        self.source_db = Path(source_db).expanduser().resolve()
        self.comfy_root = Path(comfy_root).expanduser().resolve()
        self.comfy_input_dir = Path(comfy_input_dir).expanduser().resolve()
        self.comfy_output_dir = Path(comfy_output_dir).expanduser().resolve()
        self.db_path = self.data_root / "cast.db"
        self.upload_dir = self.data_root / "uploads"
        self.output_dir = self.data_root / "outputs"
        self._mint_lock = threading.Lock()

    @classmethod
    def from_env(cls):
        data_root = os.environ.get("CAST_DATA_ROOT", str(Path.cwd() / "cast-data"))
        source_db = os.environ.get(
            "CAST_SOURCE_DB", str(Path.cwd() / "source.db")
        )
        comfy_root = os.environ.get("CAST_COMFY_ROOT", str(Path.cwd() / "ComfyUI"))
        input_dir = os.environ.get("CAST_COMFY_INPUT_DIR", str(Path(comfy_root).expanduser() / "input"))
        output_dir = os.environ.get("CAST_COMFY_OUTPUT_DIR", str(Path(comfy_root).expanduser() / "output"))
        return cls(data_root, source_db, comfy_root, input_dir, output_dir)

    @contextmanager
    def connect(self):
        self.data_root.mkdir(parents=True, exist_ok=True)
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.db_path, timeout=30)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=30000")
        try:
            yield con
        finally:
            con.close()

    @contextmanager
    def source_connect(self):
        if not self.source_db.exists():
            yield None
            return
        con = sqlite3.connect(f"file:{self.source_db}?mode=ro", uri=True, timeout=30)
        con.row_factory = sqlite3.Row
        try:
            yield con
        finally:
            con.close()

    @contextmanager
    def _asset_mint_lock(self):
        with self._mint_lock:
            self.data_root.mkdir(parents=True, exist_ok=True)
            handle = (self.data_root / "asset-mint.lock").open("a+")
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                yield
            finally:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                finally:
                    handle.close()

    def init_db(self):
        with self.connect() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS actor (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT DEFAULT '',
                    locked_clause TEXT DEFAULT '', created TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS actor_override (
                    actor_id TEXT PRIMARY KEY, name TEXT, description TEXT, locked_clause TEXT
                );
                CREATE TABLE IF NOT EXISTS actor_ref (
                    id TEXT PRIMARY KEY, actor_id TEXT NOT NULL, role TEXT,
                    path TEXT NOT NULL, ref_order INTEGER DEFAULT 0, notes TEXT DEFAULT '',
                    source_asset_id INTEGER, created TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS prop (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT DEFAULT '',
                    path TEXT, kind TEXT DEFAULT 'image', created TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS setting (
                    key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS asset (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, path TEXT NOT NULL,
                    name TEXT NOT NULL, bytes INTEGER DEFAULT 0, created TEXT NOT NULL,
                    job_id TEXT
                );
                CREATE TABLE IF NOT EXISTS asset_provenance (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, asset_id TEXT NOT NULL,
                    job_id TEXT, kind TEXT, workflow_json_path TEXT, inputs_json TEXT,
                    model TEXT, seed TEXT, created TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS job (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL,
                    comfy_prompt_id TEXT, params_json TEXT NOT NULL, error TEXT,
                    created TEXT NOT NULL, started TEXT, finished TEXT, result_json TEXT
                );
                """
            )
            additive_columns = {
                "asset": {
                    "sha256": "TEXT", "width": "INTEGER", "height": "INTEGER",
                    "duration_frames": "INTEGER", "duration_seconds": "REAL",
                    "fps_num": "INTEGER", "fps_den": "INTEGER",
                    "sample_rate": "INTEGER", "has_audio": "INTEGER",
                },
                "job": {"recovery_rounds": "INTEGER DEFAULT 0"},
                "prop": {"source_asset_id": "TEXT"},
                "actor_ref": {"source_asset_id": "INTEGER"},
            }
            for table, columns in additive_columns.items():
                existing = {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
                for column, declaration in columns.items():
                    if column not in existing:
                        con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
            con.commit()

    def _source_actors(self):
        actors = []
        with self.source_connect() as con:
            if con is None:
                return actors
            try:
                rows = con.execute(
                    "SELECT id, name, description, locked_clause, created FROM actor ORDER BY id"
                ).fetchall()
            except sqlite3.Error:
                return actors
            for row in rows:
                actor_id = f"sr:{row['id']}"
                refs = []
                try:
                    ref_rows = con.execute(
                        """SELECT r.id, r.role, r.asset_id, r.ref_order, r.notes, a.path, a.kind
                           FROM actor_ref r LEFT JOIN asset a ON a.id=r.asset_id
                           WHERE r.actor_id=? ORDER BY r.ref_order, r.id""",
                        (row["id"],),
                    ).fetchall()
                except sqlite3.Error:
                    ref_rows = []
                for ref in ref_rows:
                    refs.append(
                        {
                            "id": f"sr_ref:{ref['id']}",
                            "role": ref["role"] or "reference",
                            "path": ref["path"],
                            "asset_id": ref["asset_id"],
                            "notes": ref["notes"] or "",
                            "source": "studio-reel",
                            "exists": bool(ref["path"] and Path(ref["path"]).is_file()),
                        }
                    )
                actors.append(
                    {
                        "id": actor_id,
                        "source_id": row["id"],
                        "name": row["name"],
                        "description": row["description"] or "",
                        "locked_clause": row["locked_clause"] or "",
                        "source": "studio-reel",
                        "refs": refs,
                    }
                )
        return actors

    def _local_actors(self):
        with self.connect() as con:
            rows = con.execute("SELECT * FROM actor ORDER BY created, id").fetchall()
            actors = []
            for row in rows:
                refs = con.execute(
                    "SELECT * FROM actor_ref WHERE actor_id=? ORDER BY ref_order, created, id",
                    (row["id"],),
                ).fetchall()
                actors.append(
                    {
                        "id": row["id"],
                        "name": row["name"],
                        "description": row["description"] or "",
                        "locked_clause": row["locked_clause"] or "",
                        "source": "cast",
                        "refs": [
                            {
                                "id": ref["id"],
                                "role": ref["role"] or "reference",
                                "path": ref["path"],
                                "asset_id": ref["source_asset_id"],
                                "notes": ref["notes"] or "",
                                "source": "cast",
                                "exists": Path(ref["path"]).is_file(),
                            }
                            for ref in refs
                        ],
                    }
                )
            return actors

    def _overrides(self):
        with self.connect() as con:
            return {
                row["actor_id"]: dict(row)
                for row in con.execute("SELECT * FROM actor_override").fetchall()
            }

    def list_actors(self):
        self.init_db()
        actors = self._source_actors() + self._local_actors()
        overrides = self._overrides()
        with self.connect() as con:
            for actor in actors:
                override = overrides.get(actor["id"])
                if override:
                    for key in ("name", "description", "locked_clause"):
                        if override[key] is not None:
                            actor[key] = override[key]
                extra_refs = con.execute(
                    "SELECT * FROM actor_ref WHERE actor_id=? ORDER BY ref_order, created, id",
                    (actor["id"],),
                ).fetchall()
                existing_ids = {ref["id"] for ref in actor["refs"]}
                for ref in extra_refs:
                    if ref["id"] in existing_ids:
                        continue
                    actor["refs"].append(
                        {
                            "id": ref["id"],
                            "role": ref["role"] or "reference",
                            "path": ref["path"],
                            "asset_id": ref["source_asset_id"],
                            "notes": ref["notes"] or "",
                            "source": "cast",
                            "exists": Path(ref["path"]).is_file(),
                        }
                    )
                actor["ref_count"] = len(actor["refs"])
        return actors

    def get_actor(self, identifier):
        if not identifier:
            raise ValueError("Specify a cast member name or id")
        clean = identifier.strip().lstrip("@")
        actors = self.list_actors()
        for actor in actors:
            if actor["id"] == identifier or actor["id"] == clean:
                return actor
        matches = [a for a in actors if a["name"].casefold() == clean.casefold()]
        if len(matches) == 1:
            return matches[0]
        if matches:
            return matches[0]
        available = ", ".join(a["name"] for a in actors) or "none"
        raise ValueError(f"Unknown cast member '{clean}'. Available: {available}")

    def get_ref(self, ref_id):
        """Return one reference by its public Cast or Studio Reel ID."""
        for actor in self.list_actors():
            for ref in actor["refs"]:
                if ref["id"] == ref_id:
                    return dict(ref)
        raise ValueError(f"Unknown reference '{ref_id}'")

    def create_actor(self, name, description="", locked_clause=""):
        self.init_db()
        name = str(name or "").strip()
        if not name:
            raise ValueError("Actor name is required")
        actor_id = _new_id("cast")
        with self.connect() as con:
            con.execute(
                "INSERT INTO actor (id,name,description,locked_clause,created) VALUES (?,?,?,?,?)",
                (actor_id, name, description or "", locked_clause or "", _now()),
            )
            con.commit()
        return self.get_actor(actor_id)

    def update_actor(self, identifier, fields):
        actor = self.get_actor(identifier)
        allowed = {k: fields[k] for k in ("name", "description", "locked_clause") if k in fields}
        if not allowed:
            raise ValueError("No actor fields supplied")
        with self.connect() as con:
            if actor["source"] == "studio-reel":
                con.execute(
                    """INSERT INTO actor_override (actor_id,name,description,locked_clause)
                       VALUES (?,?,?,?) ON CONFLICT(actor_id) DO UPDATE SET
                       name=excluded.name, description=excluded.description,
                       locked_clause=excluded.locked_clause""",
                    (
                        actor["id"],
                        allowed.get("name", actor["name"]),
                        allowed.get("description", actor["description"]),
                        allowed.get("locked_clause", actor["locked_clause"]),
                    ),
                )
            else:
                con.execute(
                    "UPDATE actor SET name=?, description=?, locked_clause=? WHERE id=?",
                    (
                        allowed.get("name", actor["name"]),
                        allowed.get("description", actor["description"]),
                        allowed.get("locked_clause", actor["locked_clause"]),
                        actor["id"],
                    ),
                )
            con.commit()
        return self.get_actor(actor["id"])

    def managed_roots(self):
        return (
            self.data_root.resolve(),
            self.source_db.parent.resolve(),
            self.comfy_input_dir.resolve(),
            self.comfy_output_dir.resolve(),
        )

    def resolve_managed_path(self, path, roots=None):
        candidate = Path(path).expanduser().resolve()
        allowed = tuple(Path(root).expanduser().resolve() for root in (roots or self.managed_roots()))
        if not any(candidate == root or root in candidate.parents for root in allowed):
            raise ValueError(f"path is outside managed roots: {candidate}")
        if not candidate.is_file():
            raise ValueError(f"file does not exist: {candidate}")
        return candidate

    @staticmethod
    def _within_root(root, candidate):
        return candidate == root or root in candidate.parents

    def prepare_destination(self, path, root):
        """Create a destination directory without traversing symlinked components."""
        root = Path(root).expanduser().resolve()
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = root / candidate
        candidate = Path(os.path.abspath(candidate))
        if not self._within_root(root, candidate):
            raise ValueError(f"destination is outside managed roots: {candidate}")

        root.mkdir(parents=True, exist_ok=True)
        current = root
        for part in candidate.parent.relative_to(root).parts:
            current = current / part
            if current.is_symlink():
                raise ValueError(f"destination contains a symlink: {current}")
            current.mkdir(exist_ok=True)
            resolved = current.resolve()
            if not self._within_root(root, resolved):
                raise ValueError(f"destination is outside managed roots: {resolved}")
        if candidate.is_symlink():
            raise ValueError(f"destination is a symlink: {candidate}")
        resolved_parent = candidate.parent.resolve()
        if not self._within_root(root, resolved_parent):
            raise ValueError(f"destination is outside managed roots: {resolved_parent}")
        return candidate

    @staticmethod
    def _sha256_file(path):
        digest = hashlib.sha256()
        with Path(path).open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _png_dimensions(path):
        with Path(path).open("rb") as handle:
            header = handle.read(24)
        if len(header) == 24 and header[:8] == b"\x89PNG\r\n\x1a\n" and header[12:16] == b"IHDR":
            return struct.unpack(">II", header[16:24])
        return None, None

    @classmethod
    def _media_metadata(cls, path, kind):
        metadata = {
            "width": None, "height": None, "duration_frames": None,
            "duration_seconds": None, "fps_num": None, "fps_den": None,
            "sample_rate": None, "has_audio": 0,
        }
        if kind == "image":
            try:
                from PIL import Image
                with Image.open(path) as image:
                    metadata["width"], metadata["height"] = image.size
            except Exception:
                metadata["width"], metadata["height"] = cls._png_dimensions(path)
            return metadata
        try:
            result = subprocess.run(
                ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                capture_output=True, text=True, timeout=30, check=False,
            )
            data = json.loads(result.stdout or "{}") if result.returncode == 0 else {}
        except Exception:
            data = {}
        streams = data.get("streams") or []
        video = next((s for s in streams if s.get("codec_type") == "video"), {})
        audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
        try:
            metadata["duration_seconds"] = float((data.get("format") or {}).get("duration") or video.get("duration") or 0) or None
        except (TypeError, ValueError):
            pass
        if video:
            metadata["width"] = video.get("width")
            metadata["height"] = video.get("height")
            rate = video.get("avg_frame_rate") or video.get("r_frame_rate") or "0/1"
            try:
                num, den = (int(part) for part in rate.split("/", 1))
                if num and den:
                    metadata["fps_num"], metadata["fps_den"] = num, den
                    if metadata["duration_seconds"]:
                        metadata["duration_frames"] = round(metadata["duration_seconds"] * num / den)
            except (TypeError, ValueError):
                pass
        if audio or kind == "audio":
            metadata["has_audio"] = 1
            try:
                metadata["sample_rate"] = int(audio.get("sample_rate")) if audio.get("sample_rate") else None
            except (TypeError, ValueError):
                pass
            if metadata["duration_seconds"] and metadata["sample_rate"]:
                metadata["duration_frames"] = round(metadata["duration_seconds"] * metadata["sample_rate"])
        return metadata

    def _copy_to_uploads(self, path):
        source = self.resolve_managed_path(path)
        if self.upload_dir.resolve() in source.parents:
            return source
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        destination = self.upload_dir / f"{uuid.uuid4().hex}_{_safe_name(source)}"
        part = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.part")
        try:
            shutil.copy2(source, part)
            os.replace(part, destination)
        finally:
            if part.exists():
                part.unlink()
        return destination

    def _asset_for_import(self, path, kind="image", name=None):
        destination = self._copy_to_uploads(path)
        return self.add_asset(destination, kind=kind, name=name or destination.name)

    def add_ref(self, identifier, path=None, role="reference", notes="", asset_id=None):
        actor = self.get_actor(identifier)
        if asset_id:
            asset = self.get_asset(asset_id)
            destination = self.resolve_managed_path(asset["path"], roots=(self.data_root,))
            source_asset_id = asset["id"]
        else:
            asset = self._asset_for_import(path)
            destination = Path(asset["path"])
            source_asset_id = asset["id"]
        ref_id = _new_id("ref")
        with self.connect() as con:
            order = con.execute(
                "SELECT COALESCE(MAX(ref_order), -1) + 1 FROM actor_ref WHERE actor_id=?", (actor["id"],),
            ).fetchone()[0]
            con.execute(
                """INSERT INTO actor_ref
                   (id,actor_id,role,path,ref_order,notes,source_asset_id,created)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (ref_id, actor["id"], role, str(destination), order, notes or "", source_asset_id, _now()),
            )
            con.commit()
        return self.get_actor(actor["id"])

    def list_props(self):
        self.init_db()
        with self.connect() as con:
            rows = con.execute("SELECT * FROM prop ORDER BY created, id").fetchall()
            return [
                {
                    "id": row["id"],
                    "name": row["name"],
                    "description": row["description"] or "",
                    "path": row["path"],
                    "kind": row["kind"] or "image",
                    "source_asset_id": row["source_asset_id"],
                    "exists": bool(row["path"] and Path(row["path"]).is_file()),
                }
                for row in rows
            ]

    def add_prop(self, name, description="", path=None, kind="image", asset_id=None):
        self.init_db()
        name = str(name or "").strip()
        if not name:
            raise ValueError("Prop name is required")
        if asset_id:
            asset = self.get_asset(asset_id)
            destination = self.resolve_managed_path(asset["path"], roots=(self.data_root,))
            source_asset_id = asset["id"]
            kind = asset["kind"] or kind
        elif path:
            asset = self._asset_for_import(path, kind=kind)
            destination = Path(asset["path"])
            source_asset_id = asset["id"]
        else:
            destination = None
            source_asset_id = None
        prop_id = _new_id("prop")
        with self.connect() as con:
            con.execute(
                "INSERT INTO prop (id,name,description,path,kind,created,source_asset_id) VALUES (?,?,?,?,?,?,?)",
                (prop_id, name, description or "", str(destination) if destination else None, kind, _now(), source_asset_id),
            )
            con.commit()
        return next(p for p in self.list_props() if p["id"] == prop_id)

    def get_settings(self):
        self.init_db()
        settings = dict(DEFAULT_SETTINGS)
        stored = set()
        with self.connect() as con:
            for row in con.execute("SELECT key,value_json FROM setting"):
                stored.add(row["key"])
                try:
                    settings[row["key"]] = json.loads(row["value_json"])
                except (TypeError, json.JSONDecodeError):
                    continue
        defaults = KIND_DEFAULTS.get(settings.get("default_kind"), KIND_DEFAULTS["h3_image"])
        for key in ("width", "height", "frames"):
            if key not in stored:
                settings[key] = defaults[key]
        return settings

    def _setting_updates(self, values):
        if not isinstance(values, dict) or not values:
            raise ValueError("No settings supplied")
        unknown = set(values) - set(DEFAULT_SETTINGS)
        if unknown:
            raise ValueError(f"Unknown setting '{sorted(unknown)[0]}'. Choose from {', '.join(DEFAULT_SETTINGS)}")
        updates = {}
        if "default_kind" in values:
            value = values["default_kind"]
            if value not in KIND_DEFAULTS:
                raise ValueError(f"Unknown workflow '{value}'. Choose from {', '.join(KIND_DEFAULTS)}")
            updates["default_kind"] = value
            updates.update(KIND_DEFAULTS[value])
        for key, value in values.items():
            if key != "default_kind":
                updates[key] = value
        return updates

    def update_settings(self, values):
        self.init_db()
        updates = self._setting_updates(values)
        with self.connect() as con:
            for key, value in updates.items():
                con.execute(
                    "INSERT INTO setting (key,value_json,updated) VALUES (?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated=excluded.updated",
                    (key, json.dumps(value), _now()),
                )
            con.commit()
        return self.get_settings()

    def set_setting(self, key, value):
        return self.update_settings({key: value})

    @staticmethod
    def primary_ref(actor):
        usable = [ref for ref in actor["refs"] if ref.get("exists") and ref.get("path")]
        for role in PRIMARY_REF_ROLES:
            for ref in usable:
                if ref["role"] == role:
                    return ref
        return usable[0] if usable else None

    def _extract_mentions(self, prompt, actors):
        cleaned = prompt
        mentioned = []
        for actor in sorted(actors, key=lambda a: len(a["name"]), reverse=True):
            pattern = re.compile(
                r"(?<![A-Za-z0-9_])@" + re.escape(actor["name"]) + r"(?![A-Za-z0-9_])",
                re.IGNORECASE,
            )
            cleaned, count = pattern.subn(actor["name"], cleaned)
            if count:
                mentioned.append(actor)
        leftovers = re.findall(r"(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)", cleaned)
        if leftovers:
            available = ", ".join(a["name"] for a in actors) or "none"
            raise ValueError(
                f"Unknown cast member '{leftovers[0]}'. Available: {available}"
            )
        return cleaned, mentioned

    def enqueue_generation(
        self,
        prompt,
        actor=None,
        kind=None,
        width=None,
        height=None,
        frames=None,
        seed=None,
        prop_ids=None,
        start_frame_path=None,
        end_frame_path=None,
    ):
        self.init_db()
        prompt = str(prompt or "").strip()
        if not prompt:
            raise ValueError("A generation prompt is required")
        actors = self.list_actors()
        cleaned, mentioned = self._extract_mentions(prompt, actors)
        selected = []
        if actor:
            selected.append(self.get_actor(actor))
        for item in mentioned:
            if item["id"] not in {a["id"] for a in selected}:
                selected.append(item)
        settings = self.get_settings()
        kind = kind or settings["default_kind"]
        if kind not in KIND_DEFAULTS:
            raise ValueError("Cast V1 supports h3_image, h3_image_edit, and h3_video")
        if kind == settings["default_kind"]:
            default_width = settings["width"]
            default_height = settings["height"]
            default_frames = settings["frames"]
        else:
            default_width = KIND_DEFAULTS[kind]["width"]
            default_height = KIND_DEFAULTS[kind]["height"]
            default_frames = KIND_DEFAULTS[kind]["frames"]
        refs = []
        for item in selected:
            primary = self.primary_ref(item)
            if primary:
                refs.append(primary["path"])
            elif kind != "h3_video":
                raise ValueError(f"Cast member '{item['name']}' has no usable reference files")
        props = self.list_props()
        wanted_props = {prop_ids} if isinstance(prop_ids, str) else set(prop_ids or [])
        known_props = {prop["id"] for prop in props}
        if wanted_props - known_props:
            raise ValueError(f"Unknown prop id: {sorted(wanted_props - known_props)[0]}")
        for prop in props:
            if prop["id"] in wanted_props:
                if not prop["exists"]:
                    raise ValueError(f"Prop '{prop['name']}' has no usable file")
                refs.append(prop["path"])
        if start_frame_path is None and selected and kind == "h3_video":
            primary = self.primary_ref(selected[0])
            if primary is None:
                raise ValueError(f"Cast member '{selected[0]['name']}' has no usable reference files")
            start_frame_path = primary["path"]
        for label, path in (("start frame", start_frame_path), ("end frame", end_frame_path)):
            if path is not None:
                if not Path(path).is_file():
                    raise ValueError(f"{label} file does not exist: {path}")
                self.resolve_managed_path(path)
        for ref_path in refs:
            self.resolve_managed_path(ref_path)
        identity = []
        for item in selected:
            description = (item.get("description") or "").strip()
            locked = (item.get("locked_clause") or "").strip()
            if description or locked:
                identity.append(f"Character {item['name']}:")
                if description:
                    identity.append(f"Description: {description}")
                if locked:
                    identity.append(f"Locked identity: {locked}")
        if identity:
            cleaned = cleaned + "\n\n" + "\n".join(identity)
        job_id = _new_id("job")
        params = {
            "job_id": job_id,
            "kind": kind,
            "prompt": cleaned,
            "mention_actor_ids": [a["id"] for a in selected],
            "ref_asset_paths": list(dict.fromkeys(refs)),
            "start_frame_path": start_frame_path,
            "end_frame_path": end_frame_path,
            "width": int(width if width is not None else default_width),
            "height": int(height if height is not None else default_height),
            "frames": int(frames if frames is not None else default_frames),
            "seed": seed,
            "params": {"steps": int(settings["steps"])},
        }
        validate_params(params)
        with self.connect() as con:
            con.execute(
                """INSERT INTO job (id,kind,state,params_json,created)
                   VALUES (?,?,?,?,?)""",
                (job_id, kind, "queued", json.dumps(params), _now()),
            )
            con.commit()
        return self.get_job(job_id)

    def get_job(self, job_id):
        self.init_db()
        with self.connect() as con:
            row = con.execute("SELECT * FROM job WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise ValueError(f"Unknown job '{job_id}'")
        return dict(row)

    def list_jobs(self, limit=30):
        self.init_db()
        with self.connect() as con:
            rows = con.execute("SELECT * FROM job ORDER BY created DESC LIMIT ?", (limit,)).fetchall()
            return [dict(row) for row in rows]

    def claim_job(self):
        self.init_db()
        with self.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute(
                "SELECT * FROM job WHERE state='queued' ORDER BY created LIMIT 1"
            ).fetchone()
            if row is None:
                con.commit()
                return None
            changed = con.execute(
                "UPDATE job SET state='submitting', started=? WHERE id=? AND state='queued'",
                (_now(), row["id"]),
            ).rowcount
            con.commit()
            if not changed:
                return None
            return self.get_job(row["id"])

    def update_job(self, job_id, state, expected_states=None, **fields):
        self.init_db()
        allowed = {"comfy_prompt_id", "error", "result_json", "finished", "recovery_rounds"}
        values = {k: v for k, v in fields.items() if k in allowed}
        values["state"] = state
        assignments = ", ".join(f"{key}=?" for key in values)
        sql = f"UPDATE job SET {assignments} WHERE id=?"
        params = [*values.values(), job_id]
        if expected_states is not None:
            states = tuple(expected_states)
            if not states:
                return None
            sql += " AND state IN (" + ",".join("?" for _ in states) + ")"
            params.extend(states)
        with self.connect() as con:
            cursor = con.execute(sql, params)
            con.commit()
            if cursor.rowcount != 1:
                return None
        return self.get_job(job_id)

    def _record_provenance(self, con, asset_id, job_id, kind, provenance):
        if not provenance:
            return
        workflow_path = provenance.get("workflow_path") or provenance.get("workflow_json_path") or ""
        inputs = provenance.get("inputs") or {}
        duplicate = con.execute(
            "SELECT 1 FROM asset_provenance WHERE asset_id=? AND job_id=? AND workflow_json_path=? LIMIT 1",
            (asset_id, job_id, workflow_path),
        ).fetchone()
        if duplicate:
            return
        con.execute(
            """INSERT INTO asset_provenance
               (asset_id,job_id,kind,workflow_json_path,inputs_json,model,seed,created)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                asset_id, job_id, kind or provenance.get("kind"), workflow_path,
                json.dumps(inputs, default=str), provenance.get("model") or "",
                str(provenance.get("seed")) if provenance.get("seed") is not None else None, _now(),
            ),
        )

    def add_asset(self, path, kind="image", name=None, job_id=None, provenance=None, dedupe=False):
        self.init_db()
        path = self.resolve_managed_path(path, roots=(self.data_root,))
        sha256 = self._sha256_file(path)
        metadata = self._media_metadata(path, kind)
        with self.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            if dedupe:
                existing = con.execute(
                    "SELECT * FROM asset WHERE sha256=? ORDER BY created LIMIT 1", (sha256,)
                ).fetchone()
                if existing is not None and Path(existing["path"]).is_file():
                    self._record_provenance(con, existing["id"], job_id, kind, provenance)
                    con.commit()
                    return dict(existing)
            asset_id = _new_id("asset")
            con.execute(
                """INSERT INTO asset
                   (id,kind,path,name,bytes,created,job_id,sha256,width,height,duration_frames,
                    duration_seconds,fps_num,fps_den,sample_rate,has_audio)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    asset_id, kind, str(path), name or path.name, path.stat().st_size, _now(), job_id,
                    sha256, metadata["width"], metadata["height"], metadata["duration_frames"],
                    metadata["duration_seconds"], metadata["fps_num"], metadata["fps_den"],
                    metadata["sample_rate"], metadata["has_audio"],
                ),
            )
            self._record_provenance(con, asset_id, job_id, kind, provenance)
            con.commit()
        return self.get_asset(asset_id)

    def mint_asset(self, source, kind="image", name=None, job_id=None, provenance=None):
        source = self.resolve_managed_path(source)
        sha256 = self._sha256_file(source)
        with self._asset_mint_lock():
            if job_id:
                with self.connect() as con:
                    existing = con.execute(
                        "SELECT * FROM asset WHERE sha256=? AND job_id=? ORDER BY created LIMIT 1",
                        (sha256, job_id),
                    ).fetchone()
                if existing is not None and Path(existing["path"]).is_file():
                    return self.add_asset(existing["path"], kind=existing["kind"], name=existing["name"], job_id=job_id, provenance=provenance, dedupe=True)

            destination_dir = self.output_dir / re.sub(r"[^A-Za-z0-9_.-]+", "_", job_id or "imports")
            final = self.prepare_destination(
                destination_dir / f"{sha256}_{_safe_name(name or source.name)}", self.output_dir
            )
            if final.exists():
                if self._sha256_file(final) != sha256:
                    raise IOError(f"content-addressed asset destination hash mismatch: {final}")
            else:
                part = final.with_name(f".{final.name}.{uuid.uuid4().hex}.part")
                try:
                    shutil.copy2(source, part)
                    if self._sha256_file(part) != sha256:
                        raise IOError(f"asset copy hash mismatch: {source}")
                    os.replace(part, final)
                finally:
                    if part.exists():
                        part.unlink()
            return self.add_asset(final, kind=kind, name=name or source.name, job_id=job_id, provenance=provenance, dedupe=True)

    def list_assets(self):
        self.init_db()
        with self.connect() as con:
            rows = con.execute("SELECT * FROM asset ORDER BY created DESC").fetchall()
            return [{**dict(row), "exists": Path(row["path"]).is_file()} for row in rows]

    def get_asset(self, asset_id):
        self.init_db()
        with self.connect() as con:
            row = con.execute("SELECT * FROM asset WHERE id=?", (asset_id,)).fetchone()
            if row is None:
                raise ValueError(f"Unknown asset '{asset_id}'")
            provenance = con.execute(
                "SELECT * FROM asset_provenance WHERE asset_id=? ORDER BY id", (asset_id,)
            ).fetchall()
        return {
            **dict(row), "exists": Path(row["path"]).is_file(),
            "provenance": [
                {**dict(item), "inputs": json.loads(item["inputs_json"] or "{}")}
                for item in provenance
            ],
        }
