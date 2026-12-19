#!/usr/bin/env python3
"""Build the "Dive Analyser Photos" iPhone Shortcut (unsigned plist).

The Shortcut asks for the member's personal link on install (Compte → Photos),
reads the clips waiting at that link, saves each to Photos, then reports it
saved so it is not offered again. Sign the output on a Mac before committing:

    python3 frontend/scripts/build-photos-shortcut.py /tmp/unsigned.shortcut
    shortcuts sign -m anyone -i /tmp/unsigned.shortcut \
        -o "frontend/public/shortcuts/Dive Analyser Photos.shortcut"
"""
import plistlib
import sys

# Fixed ids keep the file reproducible.
TEXT, FEED, CLIPS, LOOP, CLIP_URL, VIDEO, SAVE, DONE_URL, DONE = (
    f"6D1C0A50-0000-4000-8000-00000000000{i}" for i in range(9)
)
GROUP = "6D1C0A50-0000-4000-8000-0000000000FF"
REPEAT_ITEM = {"Type": "Variable", "VariableName": "Repeat Item"}


def output(uuid, name):
    return {"OutputUUID": uuid, "Type": "ActionOutput", "OutputName": name}


def attachment(value):
    return {"Value": value, "WFSerializationType": "WFTextTokenAttachment"}


def text(value):
    return {
        "Value": {"string": "\ufffc", "attachmentsByRange": {"{0, 1}": value}},
        "WFSerializationType": "WFTextTokenString",
    }


def action(identifier, **parameters):
    return {"WFWorkflowActionIdentifier": f"is.workflow.actions.{identifier}", "WFWorkflowActionParameters": parameters}


def dictionary_value(uuid, source, key):
    return action("getvalueforkey", UUID=uuid, WFInput=attachment(source), WFDictionaryKey=key,
                  WFGetDictionaryValueType="Value")


ACTIONS = [
    action("gettext", UUID=TEXT, WFTextActionText=""),
    action("downloadurl", UUID=FEED, WFURL=text(output(TEXT, "Text")), WFHTTPMethod="GET"),
    dictionary_value(CLIPS, output(FEED, "Contents of URL"), "clips"),
    action("repeat.each", UUID=LOOP, GroupingIdentifier=GROUP, WFControlFlowMode=0,
           WFInput=attachment(output(CLIPS, "Dictionary Value"))),
    dictionary_value(CLIP_URL, REPEAT_ITEM, "url"),
    action("downloadurl", UUID=VIDEO, WFURL=text(output(CLIP_URL, "Dictionary Value")), WFHTTPMethod="GET"),
    action("savetocameraroll", UUID=SAVE, WFInput=attachment(output(VIDEO, "Contents of URL"))),
    dictionary_value(DONE_URL, REPEAT_ITEM, "done_url"),
    action("downloadurl", UUID=DONE, WFURL=text(output(DONE_URL, "Dictionary Value")), WFHTTPMethod="POST"),
    action("repeat.each", GroupingIdentifier=GROUP, WFControlFlowMode=2),
]

SHORTCUT = {
    "WFWorkflowActions": ACTIONS,
    "WFWorkflowClientVersion": "2607.0.2",
    "WFWorkflowMinimumClientVersion": 900,
    "WFWorkflowMinimumClientVersionString": "900",
    "WFWorkflowHasOutputFallback": False,
    "WFWorkflowHasShortcutInputVariables": False,
    "WFWorkflowIcon": {"WFWorkflowIconStartColor": 463140863, "WFWorkflowIconGlyphNumber": 59511},
    "WFWorkflowImportQuestions": [{
        "ActionIndex": 0,
        "Category": "Parameter",
        "DefaultValue": "",
        "ParameterKey": "WFTextActionText",
        "Text": "Colle ton lien Dive Analyser (Compte → Photos) / Paste your Dive Analyser link (Account → Photos)",
    }],
    "WFWorkflowInputContentItemClasses": [],
    "WFWorkflowOutputContentItemClasses": [],
    "WFWorkflowTypes": [],
    "WFQuickActionSurfaces": [],
}

if __name__ == "__main__":
    with open(sys.argv[1], "wb") as handle:
        plistlib.dump(SHORTCUT, handle, fmt=plistlib.FMT_BINARY)
