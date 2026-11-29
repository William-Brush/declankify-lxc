# Build the iPhone Shortcut once, share it as a link

Written 2026-11-25. **Nothing in this guide has been tried on a phone yet.** It cannot be made on the server: a Shortcut is built in the Shortcuts app on an iPhone, and Apple creates the shareable link there. What this guide gives you is the exact recipe, what is confirmed from Apple's documentation, and what you must test first.

## What a client gets
One tap on a link (`https://www.icloud.com/shortcuts/<id>`), then **Get Shortcut**. The Shortcut asks for two things that are not in the link: the **bucket name** (for example `rosse-realty`) and the **upload token**. You give those to the client yourself. The token is shown to you once by the installer; it can only upload memos, so a leaked Shortcut cannot read anyone's audio.

## Confirmed from Apple's documentation
- You share from the shortcut editor with **Copy iCloud Link**; the link has the form `https://www.icloud.com/shortcuts/<shortcut ID>` ([Share shortcuts](https://support.apple.com/guide/shortcuts/share-shortcuts-apdf01f8c054/ios)). Sharing as a file is also possible; Apple keeps a copy of a file shared with "Anyone" for validation.
- **Import questions** keep personal data out of the shared copy: a field that has an import question is cleared when the shortcut is shared, and the recipient fills in their own value ([Add import questions](https://support.apple.com/guide/shortcuts/add-import-questions-to-shared-shortcuts-apdf330fd3a0/ios)). Apple's page says the questions are asked "when the shortcut is run"; whether that means once on adding or on every run is something to watch for on a real phone.
- **Get Contents of URL** can use method `PUT`, and with `POST`, `PUT` or `PATCH` it has a **Request Body** that can be JSON, Form or File ([Request your first API](https://support.apple.com/guide/shortcuts/request-your-first-api-apd58d46713f/ios)).

## Not confirmed (test these first, spike S1)
1. **Multipart upload.** Apple's page does not say that a Form body can carry a *file* part, or that the request is `multipart/form-data`. Intake needs two parts: `audio` (the m4a) and `transcript`.
2. **Custom header.** Apple's page does not mention headers. Intake needs `X-API-Key: <token>`.
3. **Import question on a header or URL value.** The page does not say which parameters allow one. Fallback that should work: put the token in a **Text** action at the top of the Shortcut, put the import question on that Text action, and use the Text action's output in the header.
4. **Transcription action.** Pick the on-device transcription action available on your iOS version (see `projects/DeClankify/01_feasibility/questions/q04*`); its name differs by version and I have not checked.
5. **Record Audio output.** I believe it produces an m4a; confirm the file type before relying on it.
6. **memo id.** Resolved 2026-11-25: intake accepts a plain id of 8-64 letters, digits, `-` or `_`, so the Shortcut builds `RR-` + date + time + random digits (see the recipe). Still untested on a phone: that the Format Date custom pattern `yyyyMMdd` / `HHmm` and the Random Number action behave as described.

## The recipe (adjust once the tests above pass)
1. **Text** "Bucket" with the import question *"Bucket name (given to you)"*.
2. **Text** "Token" with the import question *"Upload token (given to you)"*.
3. **Record Audio** (finish on tap).
4. **Transcribe** the recording to text (on device).
5. **Memo id** ("Memo ID" is only the name of a variable we create; Apple has no such thing). Four actions, in order:
   - **Format Date**: Date = the built-in **Current Date**, Date Format = Custom, Format String `yyyyMMdd-HHmm` (output like `20261125-0930`).
   - **Random Number**: minimum 100000, maximum 999999.
   - **Text**: `RR-` + the Formatted Date + `-` + the Random Number. Example output: `RR-20261125-0930-482913`. Use your own client prefix (`RR` = Rosse Realty).
   - **Set Variable**: input is that Text, variable name `Memo ID`.
   - Then insert the **Memo ID** variable at the end of the URL (step 6). Check first with a **Show Result** after the Text action. Not yet tried on a phone: that the hyphen inside the custom format string works.
   - Optional **title**: add a Form row `title`, type Text, value = the recording's name or a place label. It is stored for people to read and never names anything on disk.
6. **Get Contents of URL**
   - URL: `https://<funnel-node-name>/v1/buckets/` + Bucket + `/memos/` + memo id. The node name is public by design (it appears in certificate logs) and contains no client name. The Funnel does not exist yet; until it does, test over home Wi-Fi with the LAN override from `README.md` step 6 (plain HTTP, test token only).
   - Method: `PUT`
   - Headers: `X-API-Key` = Token
   - Request Body: Form, `audio` = the recording (File), `transcript` = the transcript text.
7. **Show Notification**: success on `200`/`201`. On any error, keep the recording and say so, so the client can tap again. (The same memo id makes a retry safe.)
8. Name it something plain, give it a clear icon, and set it as the Action Button action on the phone if wanted.

## Share it
In the editor: share control, **Copy iCloud Link**, send the link. Check that the link's page shows no token or bucket name. Then **test the link on a second phone** (or a fresh install) before sending it to a client. Send the bucket name and token separately, never in the same message as the link.

## If a token leaks or the client changes phone
Rotate it: `bash /opt/declankify/bootstrap.sh --client <slug> --rotate-token` in a terminal. The old token stops working at once; send the new one. The link itself does not change.
