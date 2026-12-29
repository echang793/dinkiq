"""Build static/shortcut/send-to-dinkiq.shortcut: Photos -> Share -> Send to DinkIQ.

Signing sends the file to Apple, so nothing personal is in it: the app's address and the upload-only
key are asked for when the shortcut is added. macOS only.

    python3 scripts/make_shortcut.py
"""

import plistlib
import subprocess
import tempfile
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "static" / "shortcut" / "send-to-dinkiq.shortcut"
KEY = "5B0C6E0A-6B0B-4C57-9C39-6A5D6E1F2A10"      # the action holding the key, referred to by the header
SENT = "5B0C6E0A-6B0B-4C57-9C39-6A5D6E1F2A11"


def action(name: str, **params) -> dict:
    return {"WFWorkflowActionIdentifier": f"is.workflow.actions.{name}", "WFWorkflowActionParameters": params}


def text(string: str, attachments: dict | None = None) -> dict:
    value = {"string": string, **({"attachmentsByRange": attachments} if attachments else {})}
    return {"Value": value, "WFSerializationType": "WFTextTokenString"}


def question(index: int, key: str, prompt: str) -> dict:
    return {"ActionIndex": index, "Category": "Parameter", "ParameterKey": key, "Text": prompt, "DefaultValue": ""}


header = {"WFItemType": 0, "WFKey": text("Authorization"),
          "WFValue": text("\ufffc", {"{0, 1}": {"OutputUUID": KEY, "Type": "ActionOutput", "OutputName": "Text"}})}
SHORTCUT = {
    "WFWorkflowMinimumClientVersion": 900, "WFWorkflowMinimumClientVersionString": "900",
    "WFWorkflowIcon": {"WFWorkflowIconStartColor": 4274264319, "WFWorkflowIconGlyphNumber": 59818},
    "WFWorkflowTypes": ["ActionExtension"], "WFWorkflowHasShortcutInputVariables": True,
    "WFWorkflowInputContentItemClasses": ["WFAVAssetContentItem", "WFGenericFileContentItem"],
    "WFWorkflowOutputContentItemClasses": [],
    "WFWorkflowImportQuestions": [question(0, "WFTextActionText", "Paste the KEY from DinkIQ (Settings)"),
                                  question(1, "WFURL", "Paste the ADDRESS from DinkIQ (Settings)")],
    "WFWorkflowActions": [
        action("gettext", UUID=KEY, WFTextActionText=""),
        action("downloadurl", UUID=SENT, WFURL="", WFHTTPMethod="POST", ShowHeaders=True, WFHTTPBodyType="File",
               WFHTTPHeaders={"Value": {"WFDictionaryFieldValueItems": [header]}, "WFSerializationType": "WFDictionaryFieldValue"},
               WFRequestVariable={"Value": {"Type": "ExtensionInput"}, "WFSerializationType": "WFTextTokenAttachment"}),
        action("notification", WFNotificationActionTitle="DinkIQ", WFNotificationActionBody="Sent. Open DinkIQ to mark the court."),
    ],
}


def main() -> None:
    OUT.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        plain = Path(tmp) / "Send to DinkIQ.shortcut"
        plain.write_bytes(plistlib.dumps(SHORTCUT, fmt=plistlib.FMT_BINARY))
        subprocess.run(["shortcuts", "sign", "--mode", "anyone", "--input", str(plain), "--output", str(OUT)],
                       check=True, timeout=60)
    print(OUT, OUT.stat().st_size)


if __name__ == "__main__":
    main()
