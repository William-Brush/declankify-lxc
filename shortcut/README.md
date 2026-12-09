# The iPhone side

The client never installs an app. They get an Apple Shortcut that records a memo, transcribes it on the phone, and uploads the audio and the transcript to intake. `make_shortcut.py` writes the Shortcut files, so they are built the same way every time instead of by hand in the Shortcuts editor.

## The three Shortcuts
| Shortcut | What it does |
|---|---|
| **Quick Memo** | records a short memo, transcribes it on the phone, uploads it to the client's `memos/` folder. If the upload fails, the recording is saved to `Shortcuts/DeClankify/<memo id>.m4a` so nothing is lost. This is the one the Action Button runs. |
| **Start Meeting Recording** | starts a Voice Memos recording with no time limit and says how to upload it afterwards. It holds no server, bucket or token. |
| **Upload Meeting** | from the share sheet only (Voice Memos > Share > Upload Meeting): transcribes the recording and uploads it to `meetings/`, titled with the recording's name. |

Each memo gets an id like `MEMO-20261125-0930-482913` (prefix, date, time, random digits). Re-uploading the same memo is safe: intake answers 200 for an identical upload and stores nothing twice.

## Build them (on a Mac)
Needs macOS with the Shortcuts app and its `shortcuts` command, and Python 3.
```bash
cd shortcut
DECLANKIFY_SERVER=https://declankify.<your-tailnet>.ts.net python3 make_shortcut.py quick
DECLANKIFY_SERVER=https://declankify.<your-tailnet>.ts.net python3 make_shortcut.py upload-meeting
python3 make_shortcut.py start-meeting
```
Each writes `unsigned/<name>.shortcut`. `DECLANKIFY_SERVER` is the intake address from Install step 7; it must be `https://`. `DECLANKIFY_MEMO_PREFIX` changes the memo id prefix (default `MEMO-`). The files hold no bucket and no token: those are import questions, asked when the Shortcut is added.

Apple only imports signed Shortcuts:
```bash
shortcuts sign -i "unsigned/Quick Memo.shortcut" -o "Quick Memo.shortcut"
```
Never sign with `--mode anyone`.

**Test copies.** `python3 make_shortcut.py quick --test <token-file>` builds `Quick Memo TEST`, which uploads to `http://127.0.0.1:8000` (an intake running on the Mac) with the token read from the file, and takes its audio from the Shortcut's input instead of the microphone. Run test copies from Terminal, for example `shortcuts run "Upload Meeting" --input-path meeting.m4a`. Delete them after use.

## Give it to the client
1. Send the signed `.shortcut` files (AirDrop or Messages). Opening one shows the import sheet.
2. When asked, they enter the **bucket name** (their client slug) and the **upload token** shown once by the installer. Send those separately from the files.
3. On an iPhone with an Action Button: **Settings > Action Button > Shortcut**, then choose **Quick Memo**. One press now starts a memo.
4. Test it together: record a short memo and check that it shows up on their review page within a few minutes.

The upload token can only upload. It cannot read, list or download anything, so a lost phone or a leaked Shortcut exposes no recordings.

## When a token leaks or the phone changes
On the server, from a real terminal: `bash /opt/declankify/bootstrap.sh --client <slug> --rotate-token`. The old token stops working once intake restarts (the script does that). The client re-imports the Shortcut and enters the new token (or edits the Token text at the top of the Shortcut).
