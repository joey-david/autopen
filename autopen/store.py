"""Local profile + hybrid semantic/lexical answer store for autopen."""

from __future__ import annotations

import datetime as dt
import difflib
import json
import os
import re
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any

import numpy as np
import yaml

EMBED_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
DEFAULT_DATA_DIR = Path.home() / ".local" / "share" / "autopen"

# Fields we never auto-fill or capture by default.
SENSITIVE_PATTERNS = re.compile(
    r"\b("
    r"password|passwd|passcode|mot\s+de\s+passe|pin\b|otp|totp|2fa|cvv|cvc|csc|"
    r"card\s*number|credit\s*card|debit\s*card|num[eé]ro\s+de\s+carte|"
    r"iban|bic|swift|routing\s*number|account\s*number|rib|"
    r"ssn|social\s*security|num[eé]ro\s+de\s+s[eé]curit[eé]\s+sociale|"
    r"passport\s*(no|num|number)|secret|token|api[_\s-]?key"
    r")\b",
    re.IGNORECASE,
)

# Canonical profile schema: key -> (autocomplete tokens, bilingual exact/phrase aliases).
CANONICAL_FIELDS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "first_name": (
        ("given-name",),
        ("first name", "given name", "forename", "prénom", "prenom", "consumer_first_name"),
    ),
    "last_name": (
        ("family-name",),
        ("last name", "surname", "family name", "nom de famille", "nom", "consumer_name", "consumer_last_name"),
    ),
    "full_name": (
        ("name",),
        ("full name", "your name", "name", "what is your name", "what s your name", "nom complet", "votre nom", "nom et prénom", "nom et prenom"),
    ),
    "gender": (
        ("sex",),
        ("gender", "sex", "civilité", "civilite", "sexe", "title", "salutation", "consumer_gender"),
    ),
    "email": (
        ("email",),
        ("email", "e-mail", "email address", "adresse email", "adresse e-mail", "adresse mail", "courriel", "consumer_email"),
    ),
    "backup_email": (
        (),
        ("second email", "second email address", "backup email", "secondary email", "alternative email", "autre email", "consumer_backup_email"),
    ),
    "phone": (
        ("tel", "tel-national"),
        ("phone", "phone number", "telephone", "telephone number", "mobile", "mobile number", "téléphone", "telephone", "numéro de téléphone", "numero de telephone", "portable", "consumer_phone_number"),
    ),
    "dob": (
        ("bday",),
        ("date of birth", "birth date", "birthdate", "birthday", "dob", "date de naissance", "naissance"),
    ),
    "age": (
        (),
        ("age", "âge", "your age", "votre âge"),
    ),
    "nationality": (
        (),
        ("nationality", "citizenship", "nationalité", "nationalite"),
    ),
    "address": (
        ("street-address", "address-line1"),
        ("address", "street address", "address line 1", "address + house number", "current address", "home address", "permanent address", "mailing address", "street", "adresse", "adresse postale", "rue", "consumer_address[address]"),
    ),
    "address2": (
        ("address-line2",),
        ("address line 2", "apartment", "apt", "suite", "complément d'adresse", "complement d'adresse", "bâtiment"),
    ),
    "city": (
        ("address-level2",),
        ("city", "town", "ville", "commune", "localité", "consumer_address[city]"),
    ),
    "postal_code": (
        ("postal-code",),
        ("postal code", "postcode", "zip", "zip code", "zipcode", "code postal", "cp", "consumer_address[postal_code]"),
    ),
    "region": (
        ("address-level1",),
        ("state", "province", "region", "région", "département", "departement", "county", "france_region", "state/province"),
    ),
    "country": (
        ("country", "country-name"),
        ("country", "country/region", "pays", "consumer_country"),
    ),
    "organization": (
        ("organization",),
        ("organization", "organisation", "company", "employer", "institution", "university", "université", "école", "school", "entreprise"),
    ),
    "job_title": (
        ("organization-title",),
        ("job title", "role", "position", "occupation", "profession", "poste", "fonction"),
    ),
    "website": (
        ("url",),
        ("website", "personal website", "homepage", "portfolio", "site web", "url"),
    ),
    "github": (
        (),
        ("github", "github url", "github profile", "github username"),
    ),
    "linkedin": (
        (),
        ("linkedin", "linkedin url", "linkedin profile"),
    ),
}

# Build fast reverse lookup tables once at import.
_AUTOCOMPLETE_TO_KEY: dict[str, str] = {}
_ALIAS_TO_KEY: dict[str, str] = {}


def normalize_text(text: str | None) -> str:
    """Lowercase, split camelCase, strip accents and punctuation, collapse whitespace."""
    if not text:
        return ""
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    decomposed = unicodedata.normalize("NFKD", spaced)
    ascii_ish = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^a-z0-9]+", " ", ascii_ish.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


for _k, (_acs, _aliases) in CANONICAL_FIELDS.items():
    for _ac in _acs:
        _AUTOCOMPLETE_TO_KEY[_ac.lower()] = _k
    for _al in _aliases:
        _ALIAS_TO_KEY[normalize_text(_al)] = _k


def is_sensitive_field(field: dict[str, Any]) -> bool:
    """Return True for passwords, payment cards, IBANs, SSNs, etc."""
    ftype = (field.get("type") or "").lower()
    if ftype in {"password", "file"}:
        return True
    ac = (field.get("autocomplete") or "").lower()
    if any(tok in ac for tok in ("password", "cc-", "one-time-code")):
        return True
    blob = " ".join(
        str(field.get(k) or "")
        for k in ("label", "name", "id", "placeholder", "aria_label", "section")
    )
    return bool(SENSITIVE_PATTERNS.search(blob))


def compute_age(dob_str: str) -> str | None:
    """Compute integer age in years from YYYY-MM-DD."""
    try:
        dob = dt.date.fromisoformat(dob_str.strip()[:10])
    except ValueError:
        return None
    today = dt.date.today()
    years = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
    return str(years) if 0 <= years <= 130 else None


def format_value_for_field(canonical_key: str, raw_value: str, field: dict[str, Any]) -> str:
    """Adapt a canonical profile value to the target field's format (date, select option, etc.)."""
    val = str(raw_value).strip()
    ftype = (field.get("type") or "").lower()
    placeholder = (field.get("placeholder") or "").lower()

    if canonical_key == "dob" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", val):
        y, m, d = val.split("-")
        if ftype == "date":
            return val
        if any(pat in placeholder for pat in ("dd/mm", "jj/mm")):
            return f"{d}/{m}/{y}"
        if "mm/dd" in placeholder:
            return f"{m}/{d}/{y}"

    options = field.get("options") or []
    if options:
        matched = match_option(val, options)
        if matched is not None:
            return matched

    return val


def match_option(target: str, options: list[dict[str, Any]]) -> str | None:
    """Match a target string against select/radio/listbox options, returning the best option label or value."""
    if not target or not options:
        return None
    norm_target = normalize_text(target)
    if not norm_target:
        return None

    # Common bilingual gender/yes-no synonyms so e.g. Male <-> Homme <-> M. works seamlessly.
    synonym_groups = [
        {"male", "man", "homme", "masculin", "mr", "m", "monsieur"},
        {"female", "woman", "femme", "feminin", "ms", "mrs", "mme", "madame"},
        {"yes", "oui", "true", "y"},
        {"no", "non", "false", "n"},
    ]
    target_syns = {norm_target}
    for grp in synonym_groups:
        if norm_target in grp:
            target_syns |= grp

    best_score = 0.0
    best_opt: str | None = None
    for opt in options:
        label = str(opt.get("label") or "").strip()
        value = str(opt.get("value") or "").strip()
        if not label and not value:
            continue
        nl = normalize_text(label)
        nv = normalize_text(value)
        if nl in target_syns or nv in target_syns:
            return label or value
        # Substring match (e.g. "Paris" matches "75 - Paris" or "Paris (75)").
        if norm_target and (norm_target in nl.split() or (len(norm_target) >= 3 and norm_target in nl)):
            score = 0.92 - 0.01 * abs(len(nl) - len(norm_target)) / max(len(nl), 1)
            if score > best_score:
                best_score = score
                best_opt = label or value
            continue
        ratio = max(
            difflib.SequenceMatcher(None, norm_target, nl).ratio(),
            difflib.SequenceMatcher(None, norm_target, nv).ratio(),
        )
        if ratio > best_score:
            best_score = ratio
            best_opt = label or value

    return best_opt if best_score >= 0.72 else None


class Embedder:
    """Lazy-loaded offline multilingual MiniLM embedder via fastembed."""

    def __init__(self, model_name: str = EMBED_MODEL) -> None:
        self.model_name = model_name
        self._model: Any = None
        self._failed = False

    def _load(self) -> Any:
        if self._model is not None or self._failed:
            return self._model
        try:
            from fastembed import TextEmbedding

            try:
                self._model = TextEmbedding(self.model_name, local_files_only=True)
            except Exception:
                self._model = TextEmbedding(self.model_name)
        except Exception:
            self._failed = True
            self._model = None
        return self._model

    def encode(self, texts: list[str]) -> np.ndarray | None:
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)
        model = self._load()
        if model is None:
            return None
        vecs = np.asarray(list(model.embed(texts)), dtype=np.float32)
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return vecs / norms


class FormStore:
    """Manages canonical profile (YAML) + SQLite FTS5/embedding answer dictionary."""

    def __init__(self, data_dir: Path | None = None) -> None:
        env_dir = os.environ.get("AUTOPEN_DATA_DIR")
        self.data_dir = Path(data_dir) if data_dir else (Path(env_dir) if env_dir else DEFAULT_DATA_DIR)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.data_dir, 0o700)
        except OSError:
            pass

        self.profile_path = self.data_dir / "profile.yaml"
        self.db_path = self.data_dir / "store.db"
        self.embedder = Embedder()
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass
        self._init_db()

    def close(self) -> None:
        self._conn.close()

    def _init_db(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS answers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                label TEXT NOT NULL,
                norm_label TEXT NOT NULL,
                field_name TEXT DEFAULT '',
                section TEXT DEFAULT '',
                domain TEXT DEFAULT '',
                answer TEXT NOT NULL,
                embedding BLOB,
                use_count INTEGER DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_answers_norm_label ON answers(norm_label);
            CREATE INDEX IF NOT EXISTS idx_answers_domain ON answers(domain);
            CREATE VIRTUAL TABLE IF NOT EXISTS answers_fts USING fts5(
                label, field_name, section, answer,
                content='answers', content_rowid='id'
            );
            CREATE TRIGGER IF NOT EXISTS answers_ai AFTER INSERT ON answers BEGIN
                INSERT INTO answers_fts(rowid, label, field_name, section, answer)
                VALUES (new.id, new.label, new.field_name, new.section, new.answer);
            END;
            CREATE TRIGGER IF NOT EXISTS answers_ad AFTER DELETE ON answers BEGIN
                INSERT INTO answers_fts(answers_fts, rowid, label, field_name, section, answer)
                VALUES ('delete', old.id, old.label, old.field_name, old.section, old.answer);
            END;
            CREATE TRIGGER IF NOT EXISTS answers_au AFTER UPDATE ON answers BEGIN
                INSERT INTO answers_fts(answers_fts, rowid, label, field_name, section, answer)
                VALUES ('delete', old.id, old.label, old.field_name, old.section, old.answer);
                INSERT INTO answers_fts(rowid, label, field_name, section, answer)
                VALUES (new.id, new.label, new.field_name, new.section, new.answer);
            END;
            """
        )
        self._conn.commit()

    # -- Profile operations -------------------------------------------------

    def load_profile(self) -> dict[str, Any]:
        if not self.profile_path.exists():
            return {}
        data = yaml.safe_load(self.profile_path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            return {}
        # Derive helpful virtual fields without mutating file.
        flat = self._flatten_profile(data)
        if "full_name" not in flat and flat.get("first_name") and flat.get("last_name"):
            flat["full_name"] = f"{flat['first_name']} {flat['last_name']}"
        if "age" not in flat and flat.get("dob"):
            age = compute_age(str(flat["dob"]))
            if age:
                flat["age"] = age
        return flat

    @staticmethod
    def _flatten_profile(data: dict[str, Any]) -> dict[str, str]:
        out: dict[str, str] = {}
        for k, v in data.items():
            if isinstance(v, dict):
                for sub_k, sub_v in v.items():
                    if sub_v is not None and str(sub_v).strip():
                        out[sub_k] = str(sub_v).strip()
            elif v is not None and str(v).strip():
                out[k] = str(v).strip()
        return out

    def save_profile(self, updates: dict[str, Any]) -> dict[str, Any]:
        current = {}
        if self.profile_path.exists():
            current = yaml.safe_load(self.profile_path.read_text(encoding="utf-8")) or {}
        for k, v in updates.items():
            if v is None or str(v).strip() == "":
                current.pop(k, None)
            else:
                current[k] = str(v).strip()
        self.profile_path.write_text(
            yaml.safe_dump(current, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        try:
            os.chmod(self.profile_path, 0o600)
        except OSError:
            pass
        return self.load_profile()

    # -- Answer dictionary operations ---------------------------------------

    def remember(
        self,
        label: str,
        answer: str,
        field_name: str = "",
        section: str = "",
        domain: str = "",
    ) -> int:
        """Insert or update a (label, answer) pair with its semantic embedding."""
        label = label.strip()
        answer = answer.strip()
        norm_label = normalize_text(label)
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

        # Deduplicate exact (norm_label, answer, domain) or exact (norm_label, answer).
        existing = self._conn.execute(
            """
            SELECT id, use_count FROM answers
            WHERE norm_label = ? AND answer = ? AND domain = ?
            """,
            (norm_label, answer, domain),
        ).fetchone()
        if existing:
            self._conn.execute(
                "UPDATE answers SET use_count = use_count + 1, updated_at = ? WHERE id = ?",
                (now, existing["id"]),
            )
            self._conn.commit()
            return int(existing["id"])

        embed_text = self._entry_embed_text(label, field_name, section)
        vecs = self.embedder.encode([embed_text])
        blob = vecs[0].astype(np.float32).tobytes() if vecs is not None and len(vecs) else None

        cur = self._conn.execute(
            """
            INSERT INTO answers (label, norm_label, field_name, section, domain, answer, embedding, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (label, norm_label, field_name, section, domain, answer, blob, now, now),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def remember_batch(self, items: list[dict[str, str]]) -> dict[str, int]:
        """Batch-embed and upsert captured answers in one pass."""
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        to_insert: list[dict[str, str]] = []
        updated = 0

        for item in items:
            label = (item.get("label") or "").strip()
            answer = (item.get("answer") or "").strip()
            if not label or not answer:
                continue
            domain = (item.get("domain") or "").strip()
            norm_label = normalize_text(label)
            existing = self._conn.execute(
                "SELECT id FROM answers WHERE norm_label = ? AND answer = ? AND domain = ?",
                (norm_label, answer, domain),
            ).fetchone()
            if existing:
                self._conn.execute(
                    "UPDATE answers SET use_count = use_count + 1, updated_at = ? WHERE id = ?",
                    (now, existing["id"]),
                )
                updated += 1
            else:
                to_insert.append(
                    {
                        "label": label,
                        "norm_label": norm_label,
                        "field_name": (item.get("field_name") or "").strip(),
                        "section": (item.get("section") or "").strip(),
                        "domain": domain,
                        "answer": answer,
                    }
                )

        if to_insert:
            embed_texts = [
                self._entry_embed_text(it["label"], it["field_name"], it["section"])
                for it in to_insert
            ]
            vecs = self.embedder.encode(embed_texts)
            for idx, it in enumerate(to_insert):
                blob = vecs[idx].astype(np.float32).tobytes() if vecs is not None else None
                self._conn.execute(
                    """
                    INSERT INTO answers (label, norm_label, field_name, section, domain, answer, embedding, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        it["label"],
                        it["norm_label"],
                        it["field_name"],
                        it["section"],
                        it["domain"],
                        it["answer"],
                        blob,
                        now,
                        now,
                    ),
                )

        self._conn.commit()
        return {"inserted": len(to_insert), "updated": updated}

    @staticmethod
    def _entry_embed_text(label: str, field_name: str = "", section: str = "") -> str:
        parts = [label.strip()]
        if section and normalize_text(section) != normalize_text(label):
            parts.append(section.strip())
        # Include human-readable field_name tokens (e.g. consumer_postal_code -> consumer postal code)
        if field_name:
            clean_name = re.sub(r"[\[\]_\-]+", " ", field_name).strip()
            if clean_name and normalize_text(clean_name) != normalize_text(label):
                parts.append(clean_name)
        return " | ".join(p for p in parts if p)

    # -- Tiered retrieval ---------------------------------------------------

    def _match_canonical(self, field: dict[str, Any], profile: dict[str, str]) -> tuple[str, str, float, str] | None:
        """Tier 1: Match HTML autocomplete or exact canonical alias."""
        ac = (field.get("autocomplete") or "").strip().lower()
        if ac:
            # Handle multi-token autocomplete like "billing postal-code".
            for tok in reversed(ac.split()):
                key = _AUTOCOMPLETE_TO_KEY.get(tok)
                if key and key in profile:
                    val = format_value_for_field(key, profile[key], field)
                    return key, val, 0.99, f"profile:{key} (autocomplete={tok})"

        candidates = [
            field.get("label"),
            field.get("aria_label"),
            field.get("placeholder"),
            field.get("name"),
        ]
        for raw in candidates:
            norm = normalize_text(raw)
            if not norm:
                continue
            key = _ALIAS_TO_KEY.get(norm)
            if key and key in profile:
                val = format_value_for_field(key, profile[key], field)
                return key, val, 0.96, f"profile:{key} (exact={raw})"

        # Check cleaned field name without brackets/prefix (e.g., consumer_address[city] -> city).
        name = field.get("name") or ""
        bracket = re.findall(r"\[([^\]]+)\]", name)
        for token in reversed(bracket):
            key = _ALIAS_TO_KEY.get(normalize_text(token))
            if key and key in profile:
                val = format_value_for_field(key, profile[key], field)
                return key, val, 0.94, f"profile:{key} (name-key={token})"

        return None

    def _load_all_answers(self) -> list[sqlite3.Row]:
        return list(
            self._conn.execute(
                "SELECT id, label, norm_label, field_name, section, domain, answer, embedding, use_count, updated_at "
                "FROM answers ORDER BY updated_at DESC"
            ).fetchall()
        )

    def _fts_scores(self, query_text: str) -> dict[int, float]:
        tokens = [t for t in normalize_text(query_text).split() if len(t) >= 2]
        if not tokens:
            return {}
        fts_query = " OR ".join(f'"{t}"*' for t in tokens[:8])
        try:
            rows = self._conn.execute(
                "SELECT rowid, bm25(answers_fts) AS score FROM answers_fts WHERE answers_fts MATCH ? LIMIT 25",
                (fts_query,),
            ).fetchall()
        except sqlite3.OperationalError:
            return {}
        if not rows:
            return {}
        # bm25 returns negative numbers where more negative = better. Convert to (0, 1].
        scores: dict[int, float] = {}
        best = min(r["score"] for r in rows)
        denom = abs(best) if best < 0 else 1.0
        for r in rows:
            scores[int(r["rowid"])] = min(1.0, abs(float(r["score"])) / max(denom, 1e-6))
        return scores

    def _build_field_query(self, field: dict[str, Any]) -> str:
        parts = []
        for k in ("label", "aria_label", "placeholder", "section"):
            v = (field.get(k) or "").strip()
            if v and v not in parts:
                parts.append(v)
        if not parts and field.get("name"):
            parts.append(re.sub(r"[\[\]_\-]+", " ", str(field["name"])).strip())
        return " | ".join(parts)

    def match_fields(
        self,
        fields: list[dict[str, Any]],
        domain: str = "",
        top_k: int = 3,
    ) -> list[dict[str, Any]]:
        """Run tiered retrieval (canonical profile + exact/fuzzy + FTS5 + semantic) for all fields in one batch."""
        profile = self.load_profile()
        rows = self._load_all_answers()

        # Prepare stored embedding matrix once.
        emb_ids: list[int] = []
        emb_vecs: list[np.ndarray] = []
        for r in rows:
            if r["embedding"]:
                vec = np.frombuffer(r["embedding"], dtype=np.float32)
                if vec.size:
                    emb_ids.append(int(r["id"]))
                    emb_vecs.append(vec)
        emb_matrix = np.vstack(emb_vecs) if emb_vecs else None
        id_to_row = {int(r["id"]): r for r in rows}

        # Also prepare canonical profile keys for semantic fallback (catches paraphrased labels like
        # "Where do you live?" or "Current residence city" against profile keys!).
        profile_keys = [k for k in profile if k in CANONICAL_FIELDS]
        profile_prompts = [
            f"{k.replace('_', ' ')} | " + " | ".join(CANONICAL_FIELDS[k][1][:4])
            for k in profile_keys
        ]

        # Batch-embed all non-sensitive fields + profile prompts in ONE model call.
        queries: list[str] = []
        query_indices: list[int] = []
        for idx, f in enumerate(fields):
            if is_sensitive_field(f):
                continue
            q = self._build_field_query(f)
            if q:
                queries.append(q)
                query_indices.append(idx)

        all_texts = queries + profile_prompts
        all_vecs = self.embedder.encode(all_texts) if all_texts else None
        q_vecs = all_vecs[: len(queries)] if all_vecs is not None else None
        p_vecs = all_vecs[len(queries) :] if (all_vecs is not None and profile_prompts) else None
        idx_to_qpos = {fidx: qpos for qpos, fidx in enumerate(query_indices)}

        results: list[dict[str, Any]] = []
        for idx, field in enumerate(fields):
            sensitive = is_sensitive_field(field)
            entry: dict[str, Any] = {
                "id": field.get("id"),
                "label": field.get("label") or field.get("aria_label") or field.get("placeholder") or field.get("name") or "",
                "type": field.get("type"),
                "required": bool(field.get("required")),
                "current_value": field.get("current_value", ""),
                "sensitive": sensitive,
            }
            if field.get("options"):
                opts = [o.get("label") or o.get("value") for o in field["options"] if (o.get("value") or "") != ""]
                if len(opts) > 15:
                    entry["options_sample"] = opts[:8]
                    entry["options_total"] = len(opts)
                else:
                    entry["options"] = opts
            if sensitive:
                entry["suggestion"] = None
                entry["candidates"] = []
                results.append(entry)
                continue

            # Tier 1: Deterministic canonical profile match.
            tier1 = self._match_canonical(field, profile)
            if tier1:
                ckey, cval, cconf, csrc = tier1
                entry["suggestion"] = {
                    "value": cval,
                    "confidence": round(cconf, 3),
                    "tier": "canonical",
                    "source": csrc,
                }
                entry["candidates"] = []
                results.append(entry)
                continue

            # Tier 2 + Tier 3: Hybrid lexical + semantic scoring over stored answers & profile keys.
            q_text = self._build_field_query(field)
            q_norm = normalize_text(field.get("label") or field.get("aria_label") or field.get("placeholder") or q_text)
            q_vec = q_vecs[idx_to_qpos[idx]] if (q_vecs is not None and idx in idx_to_qpos) else None
            fts_map = self._fts_scores(q_text)

            sem_map: dict[int, float] = {}
            if q_vec is not None and emb_matrix is not None and emb_matrix.shape[1] == q_vec.shape[0]:
                sims = emb_matrix @ q_vec
                for row_id, sim in zip(emb_ids, sims):
                    sem_map[row_id] = float(sim)

            scored: list[dict[str, Any]] = []
            for r in rows:
                rid = int(r["id"])
                exact_label = 1.0 if (q_norm and r["norm_label"] == q_norm) else 0.0
                fuzzy_label = (
                    difflib.SequenceMatcher(None, q_norm, r["norm_label"]).ratio()
                    if (q_norm and r["norm_label"])
                    else 0.0
                )
                sem = max(0.0, sem_map.get(rid, 0.0))
                fts = fts_map.get(rid, 0.0)
                same_domain = 1.0 if (domain and r["domain"] == domain) else 0.0

                if exact_label:
                    score = 0.93 + 0.05 * same_domain
                    tier = "exact_history"
                else:
                    # Blend semantic cosine, fuzzy label similarity, and FTS5 BM25.
                    base = max(sem, 0.75 * sem + 0.25 * fts, 0.85 * fuzzy_label)
                    score = min(0.95, base + 0.05 * same_domain)
                    tier = "semantic_history"

                if score >= 0.42:
                    val = r["answer"]
                    if field.get("options"):
                        matched_opt = match_option(val, field["options"])
                        if matched_opt is not None:
                            val = matched_opt
                    scored.append(
                        {
                            "value": val,
                            "label": r["label"],
                            "domain": r["domain"],
                            "score": round(score, 3),
                            "tier": tier,
                            "source": f"history#{rid}:{r['label']}",
                        }
                    )

            # Semantic match against canonical profile keys (catches paraphrased labels).
            if q_vec is not None and p_vecs is not None and p_vecs.shape[1] == q_vec.shape[0]:
                psims = p_vecs @ q_vec
                for pkey, psim in zip(profile_keys, psims):
                    psim_f = float(psim)
                    if psim_f >= 0.62:
                        val = format_value_for_field(pkey, profile[pkey], field)
                        scored.append(
                            {
                                "value": val,
                                "label": pkey,
                                "domain": "profile",
                                "score": round(min(0.92, psim_f), 3),
                                "tier": "semantic_profile",
                                "source": f"profile:{pkey} (semantic)",
                            }
                        )

            scored.sort(key=lambda item: item["score"], reverse=True)
            # Deduplicate identical values keeping the highest score.
            dedup: list[dict[str, Any]] = []
            seen_vals: set[str] = set()
            for item in scored:
                key_v = item["value"].strip().lower()
                if key_v not in seen_vals:
                    seen_vals.add(key_v)
                    dedup.append(item)
                if len(dedup) >= top_k:
                    break

            if dedup and dedup[0]["score"] >= 0.75:
                top = dedup[0]
                entry["suggestion"] = {
                    "value": top["value"],
                    "confidence": top["score"],
                    "tier": top["tier"],
                    "source": top["source"],
                }
                entry["candidates"] = dedup[1:]
            else:
                entry["suggestion"] = None
                entry["candidates"] = dedup

            results.append(entry)

        return results

    def search(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        """Direct hybrid search over profile + stored answers."""
        fake_field = {"id": "q", "label": query, "type": "text"}
        res = self.match_fields([fake_field], top_k=top_k)[0]
        hits: list[dict[str, Any]] = []
        if res.get("suggestion"):
            s = res["suggestion"]
            hits.append(
                {
                    "value": s["value"],
                    "score": s["confidence"],
                    "tier": s["tier"],
                    "source": s["source"],
                }
            )
        for c in res.get("candidates") or []:
            hits.append(
                {
                    "value": c["value"],
                    "score": c["score"],
                    "tier": c["tier"],
                    "source": c["source"],
                }
            )
        return hits[:top_k]

    def stats(self) -> dict[str, Any]:
        count = self._conn.execute("SELECT COUNT(*) FROM answers").fetchone()[0]
        profile = self.load_profile()
        return {
            "data_dir": str(self.data_dir),
            "profile_keys": sorted(profile.keys()),
            "stored_answers": int(count),
            "embed_model": EMBED_MODEL,
        }
