"""Build the DeClankify shortcut files. Written 2026-11-25 on macOS 27.0.1; meetings split out 2026-11-26.

Memos and meetings land in separate bucket folders (intake: /v1/buckets/<bucket>/memos|meetings/<id>):
  Quick Memo               Record Audio (short actionable notes), transcribe on device, upload to memos/.
                           On failure the recording is saved to Shortcuts/DeClankify/<memo id>.m4a.
  Start Meeting Recording  Starts a Voice Memos recording (no time limit) and says how to upload it after.
                           No server, bucket or token, so no import questions.
  Upload Meeting           Share sheet only (Voice Memos > Share > Upload Meeting): transcribe, upload to
                           meetings/ (title = the recording's name). Run with nothing shared, it only shows
                           how to share. Voice Memos gives a shortcut no audio file back, so the share is the
                           only way the recording gets out.

  DECLANKIFY_SERVER=https://declankify.<tailnet>.ts.net [DECLANKIFY_MEMO_PREFIX=AB-] \n  python3 make_shortcut.py quick|start-meeting|upload-meeting     -> unsigned/"<name>.shortcut"
        Real copies: import questions for Bucket and Token, no bucket or token inside. The server is the
        intake Funnel address; the memo prefix (default MEMO-) starts every Quick Memo id, e.g. AB-20261125-0930-482913.
  python3 make_shortcut.py quick|upload-meeting --test <token-file> -> unsigned/"<name> TEST.shortcut"
        Mac test copies: server http://127.0.0.1:8000, token read from <token-file> (throwaway, never printed),
        no import questions. Quick Memo TEST takes its audio from Shortcut Input instead of recording.
        Delete the output after importing it.

Then sign and import (unsigned files cannot be imported; never use --mode anyone):
  shortcuts sign -i "unsigned/Quick Memo.shortcut" -o "Quick Memo.shortcut"
  open "Quick Memo.shortcut"               # Shortcuts shows the import sheet
Test with:  shortcuts run "Upload Meeting" --input-path meeting.m4a
"""
import os, plistlib, sys, uuid
from pathlib import Path

OBJ = "￼"
SERVER = os.environ.get("DECLANKIFY_SERVER", "")  # the intake Funnel address; public by design (certificate logs), never a client name
TEST_SERVER = "http://127.0.0.1:8000"
MEMO_PREFIX = os.environ.get("DECLANKIFY_MEMO_PREFIX", "MEMO-")  # starts every Quick Memo id; a short client prefix


def uid():
    return str(uuid.uuid4()).upper()


def out(u, name):
    return {"Type": "ActionOutput", "OutputUUID": u, "OutputName": name}


INPUT = {"Type": "ExtensionInput"}


def att(ref):
    return {"Value": ref, "WFSerializationType": "WFTextTokenAttachment"}


def tok(*parts):
    """Text with inline variables. parts: str or a ref dict."""
    s, at = "", {}
    for p in parts:
        if isinstance(p, str):
            s += p
        else:
            at["{%d, 1}" % len(s)] = p
            s += OBJ
    if not at:
        return s
    return {"Value": {"string": s, "attachmentsByRange": at}, "WFSerializationType": "WFTextTokenString"}


def field(items):
    """Dictionary field (headers, form). items: (key, value, item_type) with 0=Text, 5=File."""
    rows = []
    for k, v, t in items:
        row = {"WFItemType": t, "WFKey": tok(k)}
        # File rows need the attachment wrapped twice; any other encoding silently drops the file
        # (probed on macOS 27, 2026-11-25). The editor then shows the row's value as blank.
        if t == 5:
            row["WFValue"] = {"Value": att(v), "WFSerializationType": "WFTokenAttachmentParameterState"}
        else:
            row["WFValue"] = v if isinstance(v, dict) else tok(v)
        rows.append(row)
    return {"Value": {"WFDictionaryFieldValueItems": rows}, "WFSerializationType": "WFDictionaryFieldValue"}


def act(ident, **params):
    params.setdefault("UUID", uid())
    return {"WFWorkflowActionIdentifier": ident, "WFWorkflowActionParameters": params}


class Builder:
    def __init__(self):
        self.A, self.Q = [], []

    def add(self, ident, **params):
        a = act(ident, **params)
        self.A.append(a)
        return a["WFWorkflowActionParameters"]["UUID"]

    def ask(self, question):
        """Import question on the WFTextActionText of the action just added."""
        self.Q.append({"ActionIndex": len(self.A) - 1, "Category": "Parameter", "DefaultValue": "",
                       "ParameterKey": "WFTextActionText", "Text": question})

    def if_start(self, ref):
        g = uid()
        self.add("is.workflow.actions.conditional", GroupingIdentifier=g, WFControlFlowMode=0, WFCondition=100,
                 WFInput={"Type": "Variable", "Variable": att(ref)})  # 100 = "has any value"
        return g

    def otherwise(self, g):
        self.add("is.workflow.actions.conditional", GroupingIdentifier=g, WFControlFlowMode=1)

    def end_if(self, g):
        self.add("is.workflow.actions.conditional", GroupingIdentifier=g, WFControlFlowMode=2)

    def notify(self, title, *body):
        self.add("is.workflow.actions.notification", WFNotificationActionTitle=title,
                 WFNotificationActionBody=tok(*body))

    def settings(self, test, token_file):
        """Server, Bucket, Token. Real copies: Bucket and Token are import questions (cleared when shared)."""
        server = self.add("is.workflow.actions.gettext", WFTextActionText=TEST_SERVER if test else SERVER,
                          CustomOutputName="Server")
        bucket = self.add("is.workflow.actions.gettext", WFTextActionText="example-realty" if test else "",
                          CustomOutputName="Bucket")
        if not test:
            self.ask("Bucket name (given to you)")
        token = Path(token_file).read_text().strip() if test else ""
        tkn = self.add("is.workflow.actions.gettext", WFTextActionText=token, CustomOutputName="Token")
        if not test:
            self.ask("Upload token (given to you)")
        return out(server, "Server"), out(bucket, "Bucket"), out(tkn, "Token")

    def upload(self, cfg, audio, source, kind="memos", title=None, save_on_fail=False, fail_hint=""):
        """Transcribe, build the memo id, PUT multipart to <kind>/ (memos or meetings), notify.
        Returns the response ref."""
        server, bucket, token = cfg
        tr = self.add("com.apple.ActionKit.TranscribeAudioAction",
                      AppIntentDescriptor={"TeamIdentifier": "0000000000", "BundleIdentifier": "com.apple.ActionKit",
                                           "Name": "Shortcuts", "AppIntentIdentifier": "TranscribeAudioAction"},
                      audioFile=att(audio))
        date = self.add("is.workflow.actions.format.date", WFDateFormatStyle="Custom", WFDateFormat="yyyyMMdd-HHmm",
                        WFDate=tok({"Type": "CurrentDate"}), CustomOutputName="Formatted Date")
        rand = self.add("is.workflow.actions.number.random", WFRandomNumberMinimum=100000, WFRandomNumberMaximum=999999)
        mid = self.add("is.workflow.actions.gettext",
                       WFTextActionText=tok(MEMO_PREFIX, out(date, "Formatted Date"), "-", out(rand, "Random Number")))
        self.add("is.workflow.actions.setvariable", WFVariableName="Memo ID", WFInput=att(out(mid, "Text")))
        memo = {"Type": "Variable", "VariableName": "Memo ID"}
        form = [("audio", audio, 5), ("transcript", tok(out(tr, "Transcribed Audio")), 0), ("source", source, 0)]
        if title is not None:
            form.append(("title", tok(title), 0))
        put = self.add("is.workflow.actions.downloadurl",
                       WFURL=tok(server, "/v1/buckets/", bucket, f"/{kind}/", memo),
                       WFHTTPMethod="PUT", ShowHeaders=True,
                       WFHTTPHeaders=field([("X-API-Key", tok(token), 0)]),
                       WFHTTPBodyType="Form", WFFormValues=field(form))
        resp = out(put, "Contents of URL")
        # Get Contents of URL hides the status code: success = the reply carries memo_id.
        val = self.add("is.workflow.actions.getvalueforkey", WFInput=att(resp), WFDictionaryKey="memo_id")
        g = self.if_start(out(val, "Dictionary Value"))
        self.notify("Memo sent", memo)
        self.otherwise(g)
        if save_on_fail:
            self.add("is.workflow.actions.documentpicker.save", WFInput=att(audio), WFAskWhereToSave=False,
                     WFFileDestinationPath=tok("DeClankify/", memo, ".m4a"), WFSaveFileOverwrite=False)
        self.notify("Memo NOT sent", fail_hint, "Server said: ", resp)
        self.end_if(g)
        return resp

    def write(self, name, takes_input):
        wf = {
            "WFWorkflowActions": self.A,
            "WFWorkflowClientVersion": "4018.0.4",
            "WFWorkflowMinimumClientVersion": 900,
            "WFWorkflowMinimumClientVersionString": "900",
            "WFWorkflowIcon": {"WFWorkflowIconStartColor": 4274264319, "WFWorkflowIconGlyphNumber": 59845},
            "WFWorkflowImportQuestions": self.Q,
            "WFWorkflowInputContentItemClasses": ["WFAVAssetContentItem", "WFGenericFileContentItem"] if takes_input else [],
            "WFWorkflowOutputContentItemClasses": [],
            "WFWorkflowTypes": ["ActionExtension"] if takes_input else [],  # ActionExtension = Share Sheet
            "WFQuickActionSurfaces": [],
            "WFWorkflowHasOutputFallback": False,
            "WFWorkflowHasShortcutInputVariables": takes_input,
        }
        p = Path.cwd() / "unsigned" / f"{name}.shortcut"
        p.parent.mkdir(exist_ok=True)
        plistlib.dump(wf, open(p, "wb"), fmt=plistlib.FMT_BINARY)
        print("wrote", p.name, len(self.A), "actions", len(self.Q), "import questions")


def comment(b, text, test, asks=True):
    b.add("is.workflow.actions.comment", WFCommentActionText=text + (
        "\nMAC TEST COPY: server is this Mac (127.0.0.1), throwaway test token. Not for sharing." if test else
        "\nBucket and Token are import questions, cleared when shared." if asks else ""))


def quick(test, token_file):
    b = Builder()
    comment(b, "Quick Memo (DeClankify): record a short note, transcribe on device, upload."
            + (" TEST: audio comes from Shortcut Input instead of Record Audio." if test else ""), test)
    cfg = b.settings(test, token_file)
    if test:
        audio = INPUT
    else:
        rec = b.add("is.workflow.actions.recordaudio", WFRecordingStart="Immediately", WFRecordingEnd="On Tap",
                    WFRecordingCompression="Normal")
        audio = out(rec, "Recorded Audio")
    resp = b.upload(cfg, audio, "quick-memo", save_on_fail=not test,
                    fail_hint="" if test else "Recording saved in Shortcuts/DeClankify. ")
    if test:
        b.add("is.workflow.actions.output", WFOutput=tok(resp))
    b.write("Quick Memo TEST" if test else "Quick Memo", takes_input=test)


UPLOADER = "Upload Meeting"
HOW_TO_UPLOAD = f"When the meeting ends, stop it in Voice Memos, tap the recording, tap Share, then choose {UPLOADER}."


def start_meeting(test, token_file):
    """No server, bucket or token: it only starts Voice Memos and reminds how to upload."""
    if test:
        sys.exit("start-meeting has no test copy: it uploads nothing")
    b = Builder()
    comment(b, "Start Meeting Recording (DeClankify): starts a Voice Memos recording with no time limit. "
            f"Uploading is done afterwards from Voice Memos with the {UPLOADER} share-sheet shortcut.", test,
            asks=False)
    b.add("com.apple.VoiceMemos.RecordVoiceMemoIntent",
          AppIntentDescriptor={"TeamIdentifier": "0000000000", "BundleIdentifier": "com.apple.VoiceMemos",
                               "Name": "Voice Memos", "AppIntentIdentifier": "RecordVoiceMemoIntent"})
    b.notify("Meeting recording started", HOW_TO_UPLOAD)
    b.write("Start Meeting Recording", takes_input=False)


def upload_meeting(test, token_file):
    b = Builder()
    comment(b, f"{UPLOADER} (DeClankify): share a Voice Memos recording to it; it transcribes on device and "
            "uploads to the meetings folder. Run with nothing shared, it only shows how to share.", test)
    cfg = b.settings(test, token_file)
    g = b.if_start(INPUT)
    name = b.add("is.workflow.actions.getitemname", WFInput=att(INPUT))
    resp = b.upload(cfg, INPUT, "upload-meeting", kind="meetings", title=out(name, "Name"),
                    fail_hint=f"The recording is still in Voice Memos: share it to {UPLOADER} again. ")
    b.otherwise(g)
    b.notify(f"How to use {UPLOADER}", f"In Voice Memos, tap the recording, tap Share, then choose {UPLOADER}.")
    b.end_if(g)
    if test:
        b.add("is.workflow.actions.output", WFOutput=tok(resp))
    b.write(f"{UPLOADER} TEST" if test else UPLOADER, takes_input=True)


if __name__ == "__main__":
    which = sys.argv[1]
    test = "--test" in sys.argv
    token_file = sys.argv[sys.argv.index("--test") + 1] if test else None
    if not test and which != "start-meeting" and not SERVER.startswith("https://"):
        sys.exit("set DECLANKIFY_SERVER to the intake address, e.g. https://declankify.<tailnet>.ts.net")
    {"quick": quick, "start-meeting": start_meeting, "upload-meeting": upload_meeting}[which](test, token_file)
