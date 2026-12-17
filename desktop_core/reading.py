"""Read and search an already observed Windows control tree."""
from collections import defaultdict


def chromium_content(observation):
    if observation.metadata.get("backend") != "uia":
        return None
    if not observation.metadata.get("window_class", "").startswith("Chrome_WidgetWin_"):
        return None
    nodes = observation.elements
    documents = {node.id for node in nodes if node.role == "Document"}
    if documents:
        children = defaultdict(list)
        for node in nodes:
            children[node.parent_id].append(node)
        pending = list(documents)
        seen = set(documents)
        while pending:
            for child in children[pending.pop()]:
                if child.role not in {"Pane", "Group", "Custom", "Document"} or child.actions:
                    return "document_observed"
                if child.id not in seen:
                    pending.append(child.id)
                    seen.add(child.id)
        return "document_node_only"
    shell_roles = {"Window", "Pane", "Group", "TitleBar", "Button"}
    caption_names = {"minimize", "maximize", "restore", "close", "最小化", "最大化", "关闭", "还原",
                     "關閉", "還原", "свернуть", "развернуть", "закрыть", "réduire", "agrandir", "fermer"}
    title_bars = {n.id for n in nodes if n.role == "TitleBar"}
    buttons = [n for n in nodes if n.role == "Button"]
    only_caption_buttons = all(not n.text or n.parent_id in title_bars or n.text.casefold() in caption_names
                               or (n.locator.get("automation_id") or "").casefold() in caption_names for n in buttons)
    if all(node.role in shell_roles for node in nodes) and len(buttons) <= 3 and only_caption_buttons:
        return "shell_only"
    return "controls_observed"


def find_matches(observation, query, role, root_id, exact):
    if root_id is not None:
        observation.element(root_id)
        children = defaultdict(list)
        for node in observation.elements:
            children[node.parent_id].append(node.id)
        scope = set()
        pending = [root_id]
        while pending:
            key = pending.pop()
            if key not in scope:
                scope.add(key)
                pending.extend(children[key])
    else:
        scope = None
    folded_query = query.casefold()
    folded_role = role.casefold()
    matches = []
    for node in observation.elements:
        if scope is not None and node.id not in scope:
            continue
        if folded_role and node.role.casefold() != folded_role:
            continue
        if folded_query:
            labels = ((node.text or "").casefold(), node.locator.get("name", "").casefold())
            if not any((folded_query == label if exact else folded_query in label) for label in labels):
                continue
        matches.append(node)
    return matches


def preview_match(label, query):
    width = max(240, len(query))
    if not query or len(label) <= width or query.casefold() in label[:width].casefold():
        return label[:width], 0
    folded = label.casefold()
    at = folded.find(query.casefold())
    if len(folded) != len(label):
        consumed = 0
        for index, character in enumerate(label):
            consumed += len(character.casefold())
            if consumed > at:
                at = index
                break
    start = max(0, min(len(label) - width, at - (width - len(query)) // 2))
    return label[start:start + width], start


def text_page(text, offset, limit):
    if not 0 <= offset <= len(text):
        raise ValueError("text_offset_out_of_range")
    end = min(len(text), offset + limit)
    if end < len(text):
        # Prefer a paragraph boundary. Long paragraphs still make forward progress.
        boundary = text.rfind("\n", offset, end)
        if boundary >= offset:
            end = boundary + 1
    return {"text": text[offset:end], "offset": offset, "next_offset": end if end < len(text) else None,
            "captured_chars": len(text)}
