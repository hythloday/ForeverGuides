#!/usr/bin/env python3
"""Effort-phrased arrow label synthesis for WoW: Forever compiled guides.

Converts outcome-oriented quest/objective descriptions (e.g. "Collect Murloc Eye",
"Complete [Slimy Menace]") into concise, action-oriented effort labels for the
in-game directional arrow (e.g. "Kill Murlocs", "Loot Milly's Harvest").
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Iterable

STOP_WORDS = {
    "the", "of", "a", "an", "and", "in", "on", "at", "to", "for",
    "young", "elder", "greater", "lesser", "starving", "rabid", "pygmy",
    "rusty", "black", "gray", "grey", "green", "red", "dark", "vile",
    "longshore", "highlands", "forest", "timber", "stone", "wild", "feral",
    "crazed", "insane", "rotten", "rotted", "mindless", "wretched",
    "juvenile", "pesky", "scrawny", "huge", "large", "small", "ancient",
    "venom", "web", "minor", "major", "junior", "senior", "diseased", "mangy",
    "frenzied", "plague", "blood", "shadow", "frost", "fire", "flame",
    "lost", "ornery", "vicious", "lowlands", "storm", "wind", "rot", "hide",
}

MULTI_WORD_FAMILIES: tuple[tuple[str, str], ...] = (
    ("vile fin", "Vile Fin Murlocs"),
    ("night web", "Night Web Spiders"),
    ("rot hide", "Rot Hide Gnolls"),
    ("splinter fist", "Splinter Fist Ogres"),
    ("stonesplinter", "Stonesplinter Troggs"),
    ("rockjaw", "Rockjaw Troggs"),
    ("nightbane", "Nightbane Worgen"),
    ("scarlet", "Scarlet Crusade"),
    ("shadowvale", "Shadowvale Undead"),
)

SPECIAL_PLURALS: dict[str, str] = {
    "forsaken": "Forsaken",
    "wolf": "Wolves",
    "skeletal": "Skeletons",
    "skeleton": "Skeletons",
    "defias": "Defias",
    "thief": "Thieves",
    "harpy": "Harpies",
    "cirrusfly": "Cirrusflies",
    "fly": "Flies",
    "undead": "Undead",
    "murloc": "Murlocs",
    "kobold": "Kobolds",
    "gnoll": "Gnolls",
    "spider": "Spiders",
    "boar": "Boars",
    "bear": "Bears",
    "ghoul": "Ghouls",
    "zombie": "Zombies",
    "vulture": "Vultures",
    "goretusk": "Goretusks",
    "fleshripper": "Fleshrippers",
    "harvest": "Harvest Golems",
    "riverpaw": "Riverpaw Gnolls",
    "hippogryph": "Hippogryphs",
    "ursera": "Ursera",
    "darkhound": "Darkhounds",
    "duskbat": "Duskbats",
    "shriekling": "Shrieklings",
    "vuldren": "Vuldren",
    "strider": "Striders",
    "galestrider": "Galestriders",
    "raptor": "Raptors",
    "deviate": "Deviates",
    "snapjaw": "Snapjaws",
    "al'aketh": "Al'Aketh",
    "bandit": "Bandits",
    "crawler": "Crawlers",
    "agamand": "Agamand Undead",
    "crocolisk": "Crocolisks",
    "trogg": "Troggs",
    "ogre": "Ogres",
    "worgen": "Worgen",
    "tarnished": "Tarnished",
    "rat": "Rats",
    "wendigo": "Wendigos",
    "leopard": "Leopards",
    "yeti": "Yetis",
    "troll": "Trolls",
    "orc": "Orcs",
    "naga": "Naga",
    "quilboar": "Quilboar",
    "satyr": "Satyrs",
    "elemental": "Elementals",
    "dragonkin": "Dragonkin",
    "basilisk": "Basilisks",
    "hyena": "Hyenas",
    "kodo": "Kodos",
}

USE_OBJECT_SUFFIXES = (
    "well", "fountain", "lever", "altar", "shrine", "detonator",
    "console", "brazier", "monument", "statue", "pedestal", "obelisk",
    "ley line", "formation",
)

_INTERNAL_NPC_RE = re.compile(
    r"(?:\bDNT\b|\bDND\b|\bKILL\s+CREDIT\b|\bBUNNY\b|<INTERNAL>|\[DND\]|\[DNT\])",
    re.IGNORECASE,
)


def is_internal_npc_name(name: str | None) -> bool:
    """Return True for invisible server trigger / kill-credit bunny NPC names."""
    return bool(name and _INTERNAL_NPC_RE.search(name))


def format_npc_objective_label(verb: str, npc_name: str | None, fallback_quest_name: str) -> str:
    """Build a creature/killcredit objective label, avoiding internal DNT/kill-credit dummy names."""
    if npc_name and not is_internal_npc_name(npc_name):
        return f"{verb} {npc_name}"
    return f"Complete [{fallback_quest_name}]"


def pluralize_family(word: str) -> str:
    low = word.lower()
    if low in SPECIAL_PLURALS:
        return SPECIAL_PLURALS[low]
    if low.endswith("s"):
        return word
    if low.endswith(("sh", "ch", "x", "z")):
        return word + "es"
    if low.endswith("y") and len(word) > 2 and low[-2] not in "aeiou":
        return word[:-1] + "ies"
    return word + "s"


def summarize_npcs(npc_names: Iterable[str], hint: str | None = None) -> str | None:
    """Summarize one or more NPC names into a concise 'Kill ...' effort phrase."""
    uniq = list(dict.fromkeys(
        n.strip() for n in npc_names if n and n.strip() and not is_internal_npc_name(n)
    ))
    if not uniq:
        return None
    if len(uniq) == 1:
        return f"Kill {uniq[0]}"

    # Check multi-word / faction prefix families first
    lower_names = [n.lower() for n in uniq]
    for prefix, plural in MULTI_WORD_FAMILIES:
        matches = sum(1 for ln in lower_names if prefix in ln)
        if matches >= 2 and matches * 2 >= len(uniq):
            return f"Kill {plural}"

    # Count non-stop-word tokens and contiguous bigrams across distinct NPC names
    wc: Counter[str] = Counter()
    orig: dict[str, str] = {}
    pos_sum: dict[str, int] = {}
    pos_cnt: dict[str, int] = {}
    bigram_wc: Counter[tuple[str, str]] = Counter()
    bigram_orig: dict[tuple[str, str], tuple[str, str]] = {}

    for n in uniq:
        toks = re.findall(r"[A-Za-z][A-Za-z'-]*", n)
        seen_in_n: set[str] = set()
        seen_bigrams: set[tuple[str, str]] = set()
        prev_content: tuple[int, str, str] | None = None
        for idx, tok in enumerate(toks):
            low = tok.lower()
            if low in STOP_WORDS or len(low) <= 2:
                prev_content = None
                continue
            if low not in seen_in_n:
                seen_in_n.add(low)
                wc[low] += 1
                orig.setdefault(low, tok)
            pos_sum[low] = pos_sum.get(low, 0) + idx
            pos_cnt[low] = pos_cnt.get(low, 0) + 1
            if prev_content is not None and prev_content[0] == idx - 1:
                bg = (prev_content[1], low)
                if bg not in seen_bigrams:
                    seen_bigrams.add(bg)
                    bigram_wc[bg] += 1
                    bigram_orig.setdefault(bg, (prev_content[2], tok))
            prev_content = (idx, low, tok)

    if wc:
        max_cnt = wc.most_common(1)[0][1]
        if max_cnt >= 2:
            # Prefer a shared contiguous two-word family name (e.g. "Tunnel Rat", "Loch Crocolisk")
            # over picking its first modifier word ("Tunnel" -> "Kill Tunnels", "Loch" -> "Kill Loches").
            if bigram_wc:
                best_bg, bg_cnt = bigram_wc.most_common(1)[0]
                if bg_cnt == max_cnt and bg_cnt * 2 >= len(uniq):
                    w1, w2 = bigram_orig[best_bg]
                    return f"Kill {w1} {pluralize_family(w2)}"

            tied_top = [w for w, c in wc.items() if c == max_cnt]
            # Break ties in favor of known mob families, then rightmost (head noun) position.
            tied_top.sort(
                key=lambda w: (w in SPECIAL_PLURALS, pos_sum[w] / pos_cnt[w]),
                reverse=True,
            )
            best_low = tied_top[0]
            if best_low in SPECIAL_PLURALS:
                return f"Kill {pluralize_family(orig[best_low])}"

    # Check item/objective hint for a known mob family word (e.g. "Ghoul Fang" -> "Kill Ghouls")
    if hint:
        for tok in re.findall(r"[A-Za-z][A-Za-z'-]*", hint):
            low = tok.lower()
            if low in SPECIAL_PLURALS:
                return f"Kill {SPECIAL_PLURALS[low]}"

    if wc:
        max_cnt = wc.most_common(1)[0][1]
        if max_cnt >= 2 and max_cnt * 2 >= len(uniq):
            tied_top = [w for w, c in wc.items() if c == max_cnt]
            tied_top.sort(key=lambda w: pos_sum[w] / pos_cnt[w], reverse=True)
            best_low = tied_top[0]
            return f"Kill {pluralize_family(orig[best_low])}"

    if len(uniq) == 2:
        combined = f"Kill {uniq[0]} & {uniq[1]}"
        if len(combined) <= 34:
            return combined
    return f"Kill {uniq[0]}"


def summarize_friendly_npcs(npc_names: Iterable[str]) -> str | None:
    """Summarize one or more friendly NPC names into a concise 'Talk to ...' effort phrase."""
    uniq = list(dict.fromkeys(
        n.strip() for n in npc_names if n and n.strip() and not is_internal_npc_name(n)
    ))
    if not uniq:
        return None
    if len(uniq) == 1:
        return f"Talk to {uniq[0]}"
    if len(uniq) == 2:
        combined = f"Talk to {uniq[0]} & {uniq[1]}"
        if len(combined) <= 38:
            return combined
    return f"Talk to {uniq[0]}"


def _is_use_object(obj_name: str) -> bool:
    low = obj_name.lower()
    return any(low.endswith(suf) for suf in USE_OBJECT_SUFFIXES)


def make_objective_effort_label(
    otype: str,
    raw_label: str,
    target_npc_names: Iterable[str] = (),
    target_obj_names: Iterable[str] = (),
    item_name: str | None = None,
    friendly_npc: bool = False,
) -> str:
    """Build an effort-phrased arrow label for a single quest objective."""
    npcs = [n for n in target_npc_names if n]
    objs = list(dict.fromkeys(o for o in target_obj_names if o))

    if otype in ("creature", "killcredit"):
        if npcs:
            if friendly_npc:
                return summarize_friendly_npcs(npcs) or raw_label
            return summarize_npcs(npcs, hint=raw_label) or raw_label
        return raw_label

    if otype == "item":
        if npcs:
            if friendly_npc:
                summary = summarize_friendly_npcs(npcs)
                if summary:
                    return summary
            else:
                summary = summarize_npcs(npcs, hint=item_name or raw_label)
                if summary:
                    return summary
        if objs:
            if len(objs) == 1:
                verb = "Use" if _is_use_object(objs[0]) else "Loot"
                return f"{verb} {objs[0]}"
            if item_name:
                return f"Loot {item_name}"
            return f"Loot {objs[0]}"
        if item_name:
            return f"Loot {item_name}"
        if raw_label.startswith("Collect "):
            return "Loot " + raw_label[len("Collect "):]
        return raw_label

    if otype == "object":
        if objs:
            verb = "Use" if _is_use_object(objs[0]) else "Interact with"
            return f"{verb} {objs[0]}"
        return raw_label

    return raw_label


def make_item_accept_effort_label(
    item_name: str,
    drop_npc_names: Iterable[str] = (),
    drop_obj_names: Iterable[str] = (),
) -> str:
    """Build an effort-phrased arrow label for an item-started quest accept."""
    npcs = [n for n in drop_npc_names if n]
    if npcs:
        summary = summarize_npcs(npcs, hint=item_name)
        if summary:
            return summary
    objs = list(dict.fromkeys(o for o in drop_obj_names if o))
    if objs:
        return f"Loot {objs[0]}"
    return f"Loot {item_name}"


def combine_effort_labels(labels: Iterable[str]) -> str:
    """Combine multiple objective effort labels into one concise arrow label."""
    expanded: list[str] = []
    for lbl in labels:
        s = lbl.strip() if lbl else ""
        if not s:
            continue
        if s.startswith("Kill ") and " & " in s:
            for part in s[5:].split(" & "):
                part = part.strip()
                if part:
                    expanded.append(f"Kill {part}")
        else:
            expanded.append(s)
    uniq = list(dict.fromkeys(expanded))
    if not uniq:
        return ""
    # Drop internal dummy names or generic "Complete [...]" fallbacks when concrete effort labels exist
    concrete = [
        u for u in uniq
        if not is_internal_npc_name(u) and not (u.startswith("Complete [") and u.endswith("]"))
    ]
    if concrete:
        uniq = concrete
    if len(uniq) == 1:
        return uniq[0]

    # If all objectives are "Kill <X>", summarize the mob targets together
    if all(u.startswith("Kill ") for u in uniq):
        targets = [u[5:] for u in uniq]
        summary = summarize_npcs(targets)
        if summary:
            return summary

    # If all objectives are "Talk to <X>", combine cleanly without repeating "Talk to"
    if all(u.startswith("Talk to ") for u in uniq):
        targets = [u[8:] for u in uniq]
        if len(targets) == 2:
            joined = f"Talk to {targets[0]} & {targets[1]}"
            if len(joined) <= 38:
                return joined
            return f"Talk to {targets[0]} (+1)"
        return f"Talk to {targets[0]} (+{len(targets) - 1})"

    if len(uniq) == 2:
        joined = f"{uniq[0]} & {uniq[1]}"
        if len(joined) <= 38:
            return joined
        return f"{uniq[0]} (+1)"

    first_two = f"{uniq[0]}, {uniq[1]}"
    if len(first_two) <= 32:
        return f"{first_two} (+{len(uniq) - 2})"
    return f"{uniq[0]} (+{len(uniq) - 1})"
