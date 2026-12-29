"""Project already parsed title, button and role references onto edited STN slots."""

from collections import defaultdict

from src.bdmv.disc import Finding
from src.core.i18n import translate_text


def menu_references(navigation):
    refs = defaultdict(list)

    def playback(play, origin):
        for prefix, number in (("A", play.audio), ("PG", play.subtitle)):
            if number and 0 < number < 256:
                refs[play.playlist, f"{prefix}{number}"].append(origin)

    for title in navigation.info.titles:
        for play in title.route.plays:
            playback(play, f"HDMV #{title.number}" + (" ?" if title.route.uncertain else ""))
    for action in navigation.info.buttons:
        origin = f"IG {action.playlist} · {action.page_label}/{action.button}"
        if action.play and action.play.playlist != action.playlist:
            playback(action.play, origin)
        if action.slot:
            name = action.play.playlist if action.play else ""
            refs[name, action.slot].append(origin + ("" if name else " ?"))
    for name, slot, label in navigation.track_buttons:
        if label.text:
            refs[name, slot].append(label.text + (" ?" if not name or label.uncertain else ""))
    return {key: tuple(dict.fromkeys(labels)) for key, labels in refs.items()}


def version_roles(navigation, roles, popup_free):
    versions = defaultdict(list)
    for name, labels in roles.items():
        for slot, role in labels.items():
            versions[name].append((role.label, slot, role.source))
    if navigation.audio_description and navigation.audio_description not in versions:
        versions[navigation.audio_description].append(("Audio description", navigation.description_slot, ""))
    for name, language in navigation.picture_languages:
        versions[name].append(("Alternate menu version", language, ""))
    for plain, menu in popup_free.items():
        versions[plain].append(("Version without pop-up menu", "", menu))
    return dict(versions)


def slot_changes(scope, name, prefix):
    """Track original ordinals through removals, insertions and the final permutation."""
    if prefix == "PG":
        edits, targets, orders = scope.edits, scope.targets, scope.pg_orders
    else:
        edits, targets, orders = scope.audio_edits, scope.audio_targets, scope.audio_orders
    changes = [(edit, target, edit.names.index(name)) for edit, target in zip(edits, targets) if name in edit.names]
    if not changes and name not in orders:
        return ()
    count = max((sum(t.slot.startswith(prefix) for t in item.tracks)
                 for item in scope.disc.playlists[name].items), default=0)
    removed = {target.original[i] for edit, target, i in changes if edit.delete_slot}
    slots = [n for n in range(1, count + 1) if n not in removed]
    slots.extend([0] * sum(not target.original[i] for _, target, i in changes))
    if name in orders:
        slots = [slots[n - 1] for n in orders[name]]
    changed = {target.output[i]: edit for edit, target, i in changes if target.output[i]}
    result = []
    for number, old in enumerate(slots, 1):
        edit = changed.get(number)
        action = "Replace" if edit and old else "New track" if edit else "Unchanged" if old == number else "Reordered"
        result.append((f"{prefix}{old}" if old else "", f"{prefix}{number}", action, edit.language if edit else ""))
    result.extend((f"{prefix}{old}", "", "Delete", "") for old in sorted(removed))
    return result


def menu_impact(scope):
    """A command still selects its original number after deletion or a permutation."""
    refs = scope.disc.menu_references
    for name in scope.write_playlists:
        for prefix in ("PG", "A"):
            changes = slot_changes(scope, name, prefix)
            destinations = {new: (old, action, lang) for old, new, action, lang in changes if new}
            if scope.menu_fields is None and any(not old for old, *_ in changes):
                scope.findings.append(Finding("Use player controls for new tracks", prefix, name))
            for slot, _, _, _ in changes:
                if not slot:
                    continue
                old, action, language = destinations.get(slot, ("—", "Delete", ""))
                if action == "Unchanged":
                    continue
                dest = old
                if action in ("Replace", "New track"):
                    dest = " · ".join(filter(None, (old, translate_text(action), language)))
                origins = (*refs.get((name, slot), ()), *refs.get(("", slot), ()), *refs.get((name, ""), ()))
                detail = f"{slot} → {dest} · " + (" / ".join(dict.fromkeys(origins)) or
                                                  translate_text("Menu mapping unknown. Verify playback."))
                scope.findings.append(Finding("Menu selection may change", detail, name))
