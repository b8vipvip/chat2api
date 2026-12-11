"""Selected reply variants in a conversation, shared by chat/plugin context."""
from __future__ import annotations


def reply_variant_groups(messages):
    groups = {}
    user = None
    assistants = []

    def finish():
        if not user:
            return
        retries = [index for index, row in enumerate(assistants)
                   if row.get("retryOf") == user.get("id")]
        if not retries or retries[0] == 0:
            return
        base = assistants[retries[0]-1]
        if base.get("retryOf"):
            return
        variants = [base, *(assistants[index] for index in retries)]
        selected = next((row for row in reversed(variants) if row.get("pending")), None)
        selected = selected or next((row for row in variants
                                     if row.get("id") == user.get("selectedReplyId")), None)
        selected = selected or variants[-1]
        for row in variants:
            groups[row["id"]] = (user, variants, selected)

    for message in messages:
        if message.get("role") == "user":
            finish()
            user, assistants = message, []
        elif message.get("role") == "assistant":
            assistants.append(message)
    finish()
    return groups


def selected_reply_messages(messages):
    groups = reply_variant_groups(messages)
    return [row for row in messages
            if row.get("id") not in groups or groups[row["id"]][2]["id"] == row["id"]]
