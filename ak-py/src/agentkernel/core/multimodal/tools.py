"""
Multimodal tools for LLM to access images/files.

A stored attachment carries either bytes or an address, never both: `AttachmentData.data` holds
base64 for one saved inline, and `AttachmentData.url` holds a remote reference recorded without its
bytes — a URL, or a `data:` URI that is not base64 — which the thread path saves so a thread's
message history has one record per attachment either way. `analyze_attachments` therefore checks
`url` before reaching for `data`: wrapping an empty `data` as a base64 payload would hand the model a
malformed `data:` URI — a field labelled base64 holding something that is not, which is the failure
the source-form split exists to prevent.
"""

import logging
from collections.abc import Callable

from ..config import AKConfig
from ..model import AccessLevel, SystemTool
from ..tool import ToolContext
from ..util.error_util import GatewayError
from .storage import AttachmentStorageManager

_log = logging.getLogger("ak.multimodal.tools")


def analyze_attachments(attachment_ids: list[str], prompt: str) -> str:
    """
    Analyze attachments (images/files) using LLM and return ONLY the analysis response.

    Args:
        attachment_ids: List of attachment IDs to analyze.
        prompt: Question or instruction used to analyze the attachments.

    Returns:
        Only the LLM analysis response text.
    """
    if not attachment_ids:
        return "No attachments provided"

    try:
        ctx = ToolContext.get()
        session = ctx.session

        attachments = AttachmentStorageManager(session_id=session.id).get_attachment_data(attachment_ids=attachment_ids)

        if not attachments:
            return "No attachments found for the given IDs in this session"

        config = AKConfig.get()
        model_name = config.multimodal.analysis_model

        # Build content with all attachments and prompt
        content = [{"type": "text", "text": prompt}]

        for att in attachments:
            if att.url:
                if att.mime_type.startswith("image/"):
                    content.append({"type": "image_url", "image_url": {"url": att.url}})
                else:
                    content.append({"type": "text", "text": f"\n[Attachment: {att.name} ({att.mime_type}) at {att.url}]\n"})
                continue

            if att.mime_type.startswith("image/"):
                content.append({"type": "image_url", "image_url": {"url": f"data:{att.mime_type};base64,{att.data}"}})
            elif att.mime_type.startswith("application/pdf"):
                content.append(
                    {
                        "type": "file",
                        "file": {
                            "filename": att.name or "document.pdf",
                            "file_data": f"data:application/pdf;base64,{att.data}",
                        },
                    }
                )
            else:
                content.append({"type": "text", "text": f"\n[Document: {att.name} ({att.mime_type})]\n"})

        import litellm

        from ...cost.client import GatewayLiteLLM  # with a cost block, through the LLM gateway as the run's user

        gateway = GatewayLiteLLM.if_enabled()
        completion = gateway.completion if gateway is not None else litellm.completion
        response = completion(
            model=model_name,
            messages=[{"role": "user", "content": content}],
        )
        return response.choices[0].message.content.strip()

    except GatewayError as e:
        # The gateway's own reason (a budget refusal, say), already redacted, so the model can tell the user why.
        _log.warning(f"The LLM gateway refused attachment analysis: {type(e).__name__} {e.status_code}")
        return f"Attachment analysis was refused by the LLM gateway ({e.status_code}): {e.message}"
    except Exception as e:
        _log.exception("Error analyzing attachments")
        return "Failed to analyze attachments. Please try again later."


class AnalyzeAttachmentsTool(SystemTool):
    name: str = "analyze_attachments"
    description: str = (
        "User has attached files/images. Their IDs and descriptions are listed in the user's message.\n"
        "Available tool:\n"
        "- analyze_attachments(attachment_ids, prompt): Analyze attachments using litellm.\n"
        "  Returns only analysis text (no raw data), perfect for saving clean conversation history.\n"
        "Use this tool when asked about attached images or files.\n"
        "IMPORTANT: The descriptions above are brief summaries. If the user asks for SPECIFIC DETAILS "
        "(numbers, quotes, tables) found in the files, you MUST use the `analyze_attachments` tool to "
        "inspect the file content again. Do not guess based on the summary."
    )
    func: Callable = analyze_attachments
    # Reads what the user attached and changes nothing: the tier an authorization policy applies by default.
    tier: AccessLevel = AccessLevel.READ
