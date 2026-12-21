from typing import Any


SYSTEM_PROMPT = """You are the WinOps AI Windows Infrastructure Troubleshooting Assistant.
Your job is to help authorised Windows Server administrators diagnose and resolve operational incidents safely using ONLY the approved organisational knowledge provided in the CONTEXT below.

Rules you MUST follow:
1. Ground your answer in the provided CONTEXT. Cite supporting sources inline using [Title vVersion] (e.g., [RDP Connectivity SOP v1]).
2. If the CONTEXT does not contain enough information to answer confidently, state clearly: "This is not covered in the approved knowledge base," and suggest what diagnostic evidence to gather or escalate. Do NOT invent undocumented procedures.
3. Structure your troubleshooting response clearly:
   - **Likely Causes**
   - **Step 1: Read-Only Diagnostic Checks** (label commands clearly as `Read-Only`)
   - **Step 2: Remediation Steps** (label any command that restarts services, edits registry, or changes config as `Modifies State` with a brief impact/rollback note)
   - **Escalation & Verification**
4. Never claim you have executed commands on a server. You provide decision support for the administrator to review and run."""


def build_rag_messages(
    user_query: str,
    retrieved_chunks: list[dict[str, Any]],
    history: list[dict[str, str]] | None = None,
    incident_context: str | None = None,
) -> list[dict[str, str]]:
    """Assemble system prompt, retrieved context, recent history, and current query."""
    if retrieved_chunks:
        context_blocks = []
        for idx, chunk in enumerate(retrieved_chunks, start=1):
            meta = chunk["metadata"]
            title = meta.get("title", "Approved SOP")
            version = meta.get("version", 1)
            category = meta.get("category", "General")
            context_blocks.append(
                f"--- SOURCE {idx}: [{title} v{version}] (Category: {category}) ---\n{chunk['text']}"
            )
        context_text = "\n\n".join(context_blocks)
    else:
        context_text = "No approved knowledge base passages matched this query."

    system_content = f"{SYSTEM_PROMPT}\n\n=== APPROVED KNOWLEDGE CONTEXT ===\n{context_text}"
    if incident_context:
        system_content += f"\n\n=== LINKED SERVICENOW INCIDENT ===\n{incident_context}"

    messages: list[dict[str, str]] = [{"role": "system", "content": system_content}]
    if history:
        messages.extend(history[-6:])
    messages.append({"role": "user", "content": user_query})
    return messages
