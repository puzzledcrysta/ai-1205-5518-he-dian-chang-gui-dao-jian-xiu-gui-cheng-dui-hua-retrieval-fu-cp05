"""Multi-turn coreference and nuclear equipment alias normalization engine."""

from __future__ import annotations

import re
import unicodedata
from typing import Sequence

from .contracts import DialogueTurn, ResolvedMaintQuery

# Boundaries must not rely on \b: CJK characters are word characters, so a tag
# embedded as "疏水阀RCV-209的" would otherwise be missed. Use explicit
# alphanumeric/hyphen lookarounds instead.
EQUIPMENT_CODE_PATTERN = re.compile(
    r"(?<![A-Za-z0-9-])(?:CV|MFP|RCV|COND|HP-TRB|MSR|LP-TRB|SG|RCP)[- ]?\d{1,3}[A-Z]?(?![A-Za-z0-9-])",
    re.IGNORECASE,
)

PRONOUN_ANCHORS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("该阀", ("CV-", "RCV-")),
    ("主调阀", ("CV-",)),
    ("该泵", ("MFP-", "RCP-")),
    ("这台泵", ("MFP-", "RCP-")),
    ("该缸", ("HP-TRB-", "LP-TRB-")),
    ("该设备", ()),
    ("它", ()),
    ("前序部件", ()),
    ("当前部件", ()),
)

PHASE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("REFUEL_OUTAGE", ("换料大修", "大修", "停堆换料", "REFUEL_OUTAGE", "ALARA")),
    ("COLD_SHUTDOWN", ("冷停堆", "冷态", "解体检修", "COLD_SHUTDOWN", "盘车")),
    ("HOT_STANDBY", ("热备用", "热态", "HOT_STANDBY", "冲转前")),
    ("POWER_OPS", ("满功率", "运行中", "在线巡检", "POWER_OPS")),
)

INTENT_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("DOSE_LIMIT", ("剂量", "辐射", "停留时间", "mSv", "μSv", "红区", "橙区", "ALARA")),
    ("CALIBRATION", ("标定", "回差", "LVDT", "行程", "校验", "晃度")),
    ("TOLERANCE_CHECK", ("公差", "间隙", "窜动", "壁厚", "泄漏", "油压", "温度", "℃", "MPa")),
    ("DISASSEMBLY_STEP", ("拆卸", "解体", "回装", "吊装", "隔离", "挂牌", "上锁")),
)

DEFAULT_EQUIPMENT_ALIASES: dict[str, str] = {
    "主调节阀": "CV-104B",
    "高调门": "CV-104B",
    "cv104b": "CV-104B",
    "高压缸": "HP-TRB-01",
    "汽轮机高压缸": "HP-TRB-01",
    "主给水泵": "MFP-02",
    "电动给水泵": "MFP-02",
    "凝汽器": "COND-A1",
    "汽水分离再热器": "MSR-03",
    "一回路疏水阀": "RCV-209",
}


def normalize_maint_text(raw: str) -> str:
    """Apply NFKC compatibility folding and collapse redundant whitespace."""
    folded = unicodedata.normalize("NFKC", raw or "")
    return re.sub(r"\s+", " ", folded).strip()


def canonicalize_code(token: str) -> str:
    """Normalize equipment tag formatting such as 'CV 104b' -> 'CV-104B'."""
    compact = normalize_maint_text(token).upper().replace(" ", "")
    for prefix in ("HP-TRB", "LP-TRB", "COND", "MFP", "RCV", "MSR", "RCP", "CV", "SG"):
        bare_prefix = prefix.replace("-", "")
        if compact.startswith(bare_prefix) and not compact.startswith(prefix + "-"):
            rest = compact[len(bare_prefix):].lstrip("-")
            if rest:
                return f"{prefix}-{rest}"
    return compact


def extract_equipment_tags(text: str, alias_map: dict[str, str]) -> list[str]:
    """Extract canonical equipment tags from both regex patterns and domain aliases."""
    norm = normalize_maint_text(text)
    lowered = norm.lower()
    found: list[str] = []

    for match in EQUIPMENT_CODE_PATTERN.finditer(norm):
        tag = canonicalize_code(match.group(0))
        if tag not in found:
            found.append(tag)

    for alias, target in sorted(alias_map.items(), key=lambda kv: len(kv[0]), reverse=True):
        if alias.lower() in lowered:
            canon = canonicalize_code(target)
            if canon not in found:
                found.append(canon)
    return found


def infer_plant_phase(turns: Sequence[DialogueTurn]) -> str:
    """Infer nuclear plant operational mode across conversation turns."""
    merged = " ".join(normalize_maint_text(t.text) for t in turns)
    for phase, markers in PHASE_KEYWORDS:
        if any(m.lower() in merged.lower() for m in markers):
            return phase
    return "COLD_SHUTDOWN"


def classify_maint_intent(last_text: str) -> str:
    """Classify the primary engineering question intent of the final turn."""
    norm = normalize_maint_text(last_text).lower()
    for intent, markers in INTENT_KEYWORDS:
        if any(m.lower() in norm for m in markers):
            return intent
    return "GENERAL_PROCEDURE"


def tokenize_maint_terms(text: str) -> list[str]:
    """Produce deterministic mixed CJK/code tokens for downstream retrieval."""
    norm = normalize_maint_text(text)
    tokens: list[str] = []
    for chunk in re.findall(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*|[\u4e00-\u9fff]+", norm):
        if re.fullmatch(r"[\u4e00-\u9fff]+", chunk):
            for ch in chunk:
                tokens.append(ch)
            for idx in range(len(chunk) - 1):
                tokens.append(chunk[idx: idx + 2])
        else:
            tokens.append(chunk.upper())
    seen: set[str] = set()
    ordered: list[str] = []
    for tok in tokens:
        if tok and tok not in seen:
            seen.add(tok)
            ordered.append(tok)
    return ordered


def resolve_dialogue_turns(
    dialogue_id: str,
    turns: Sequence[DialogueTurn],
    alias_map: dict[str, str] | None = None,
    explicit_hint: str | None = None,
) -> ResolvedMaintQuery:
    """Resolve conversational ellipsis/coreference into a standalone nuclear query."""
    if not turns:
        raise ValueError("dialogue turns must not be empty")

    merged_aliases = dict(DEFAULT_EQUIPMENT_ALIASES)
    if alias_map:
        merged_aliases.update(alias_map)

    history_stack: list[str] = []
    for turn in turns[:-1]:
        for tag in extract_equipment_tags(turn.text, merged_aliases):
            if tag in history_stack:
                history_stack.remove(tag)
            history_stack.append(tag)

    if explicit_hint:
        hint_canon = canonicalize_code(explicit_hint)
        if hint_canon not in history_stack:
            history_stack.append(hint_canon)

    last_raw = turns[-1].text
    last_norm = normalize_maint_text(last_raw)
    direct_tags = extract_equipment_tags(last_norm, merged_aliases)

    coref_links: dict[str, str] = {}
    notes: list[str] = []
    resolved = list(direct_tags)

    for pronoun, prefix_filter in PRONOUN_ANCHORS:
        if pronoun not in last_norm:
            continue
        candidate = None
        for tag in reversed(history_stack):
            if not prefix_filter or any(tag.startswith(pfx) for pfx in prefix_filter):
                candidate = tag
                break
        if candidate is not None:
            coref_links[pronoun] = candidate
            if candidate not in resolved:
                resolved.append(candidate)
                notes.append(f"coref '{pronoun}' -> {candidate}")

    if not resolved and history_stack:
        fallback = history_stack[-1]
        resolved.append(fallback)
        notes.append(f"carried latest context equipment {fallback}")

    phase = infer_plant_phase(turns)
    intent = classify_maint_intent(last_norm)

    rewritten_parts = [last_norm]
    for pronoun, target in coref_links.items():
        if target not in last_norm:
            rewritten_parts.append(f"[{pronoun}={target}]")
    if resolved and not any(tag in last_norm.upper() for tag in resolved):
        rewritten_parts.insert(0, " ".join(resolved))
    rewritten = " ".join(rewritten_parts).strip()

    terms = tokenize_maint_terms(rewritten)
    return ResolvedMaintQuery(
        dialogue_id=dialogue_id,
        raw_last_turn=last_raw,
        rewritten_query=rewritten,
        resolved_equipment=tuple(resolved),
        coref_links=coref_links,
        plant_phase=phase,
        intent_category=intent,
        search_terms=tuple(terms),
        resolution_notes=tuple(notes),
    )
