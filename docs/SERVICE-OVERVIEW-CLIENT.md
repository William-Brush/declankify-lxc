# DeClankify: how it works and what it does with your data

*A plain-language overview for the people who use it. Last reviewed 2026-11-29. The example uses a test contact, not a real person.*

## What it does

You finish a showing, press one button on your iPhone, and say what happened:

> "Just met Test Testerson about the house on Maple Street. They have two kids and love gardening. Remind me to call them Friday at 2 to talk about financing."

A minute or two later your review page shows what DeClankify heard, as a short list:

- **Contact:** Test Testerson (a test contact)
- **Property:** Maple Street
- **Note:** Two kids, loves gardening
- **Reminder:** Call Test Testerson about financing, Friday at 2:00 PM

You look at each item and **accept it, edit it, or cancel it**. When you are ready, you press **Run queued changes now**, and the changes are added to the lead in your CRM (Lofty): a note on the lead, and a task with the due date. You never retype anything, and you never open a laptop.

## You are always in control

- **Nothing in your CRM is changed until you press Run queued changes now.** Not when you finish recording, and not when the list appears. If you never press it, nothing is sent. (Before you decide, the system makes one read-only search for the lead's name, so it can tell you whether it was found. An administrator-only override for testing exists on our server; it cannot be triggered from your page.)
- **You can change anything first.** A name that was heard wrong has its own "Wrong name?" fix. Anything you cancel is not sent.
- **The sending step is given exactly what you approved.** If anything about a recording changes after you looked at it, the system stops and asks you to look again rather than sending something you did not see. The AI composes the wording of the note from your approved text; checking that wording in code is on our improvement list.
- **It checks the name against your CRM before you decide.** The card tells you if it found the lead in Lofty, found none (for example a misheard name, or a new contact you have not added yet), or found more than one. When it finds one, it shows that lead's address, so you can see it is the right person. If you say only one name ("add a note to Testerson"), it looks for it as a first or a last name and shows the full name it found, and that recording will not change the lead's name. When it finds several leads with the same name, it lists them with their addresses (or "no address on file") and you tap the right one. It is a heads-up: the final check happens again when you press the button.
- **You can see what was done.** The "Sent to Lofty" section lists every change by day and by lead.

## What it will and will not do in your CRM

It **can**: add a note to a lead, add a task with a due date, and fill in missing contact or property details. Notes and tasks are proven in live use. Contact and property updates are not yet confirmed against the live CRM: the AI is told to fill in only what is missing, but that is an instruction, and we are confirming how the CRM treats an existing phone number or email before relying on it.

It **cannot**, by design: create or delete leads, delete notes, tasks or any other record, send messages to anyone, change who a lead is assigned to, change a lead's stage or tags, or change any lead other than the one whose name you approved, or, when several share the name, the one you picked (it can read other leads while searching for the right one). These limits are enforced by a safety check that runs in code on our server. They are not instructions to the AI that it could be talked out of.

## How your recording is handled, step by step

1. **On your phone.** The recording is turned into text on the phone itself. The phone sends the audio and the text to your private storage on our server over an encrypted connection, using a key that only allows uploading.
2. **On our server.** Your recordings are stored in a folder that belongs only to your account. The AI reads the text of the recording and writes a short list: contact, properties, a note, reminders. The AI that reads it runs on our own server, not on a public AI service. At this stage it has no access to your CRM, and nothing it reads can make it act on anything.
3. **Automatic checks.** The AI works out due dates from the day you recorded. Ordinary software, not AI, then checks the list: it corrects the time zone and daylight saving, fills in a default time if you did not say one, and flags names, contact details and reminder wording it cannot find in what you said. You approve every date before it is sent.
4. **Your review.** You look at the list on a page that only you (and anyone you add) can open. Signing in goes through an email-based sign-in service, and the page checks that sign-in itself as well.
5. **Your press.** When you press the button, a second AI step carries out the approved changes in your CRM. It is given only the list you approved, which can quote your own words in a note or reminder. It is not given the recording or the full text, and the safety check below limits what it can do.
6. **A safety check on every change.** Before each change reaches your CRM, a checker inside that step confirms it is an allowed kind of change, on the one lead you approved. If it is not, the change is blocked and the system says so.

## If something goes wrong

- **A name that is not in your CRM:** nothing is written. The recording goes back to your queue with a plain message saying which name could not be matched. Fix the name or add the contact in your CRM, then press the button again. Nothing was written, so it is safe to try again.
- **A name that matches several leads and you have not chosen:** nothing is written. The recording comes back to your queue with the list of leads and their addresses; tap the right one and press the button again. If the right lead is not in the list, check the name or the lead in your CRM first.
- **Your CRM refuses a change:** that item shows "Didn't save to Lofty" and the rest are not affected. If every change is refused, the recording appears under "Needs a look".
- **A recording could not be understood:** it appears under "Needs a look". Nothing is sent.
- **The system never retries a send on its own after you press the button.** You decide whether to try again.
- **Pressing the button twice does not send twice.** Once a recording has been sent, it is no longer waiting.

## What is kept, and who can see it

- When several leads share a name, their names and addresses are shown on your page so you can choose, and they are removed from our records once that recording is finished.
- Your recordings, their text and the lists made from them are kept on our server in folders that belong to your account. The AI steps are only ever given one account's folders at a time.
- The system keeps a record of every change it made to your CRM and every change it was stopped from making, so a mistake can be traced. These records are kept in your account's private folders like everything else.
- Your CRM key and the AI's key are held only inside the part of the system that needs them. The page you use cannot see them.
- Access to the page is limited to an approved list of email addresses. The page's traffic (names and notes) passes through Cloudflare's network on its way to you; your recordings do not.

## Where we are today, honestly

- **Working today:** the recording-to-review flow, the review page (used on a real iPhone), the name check, and sending approved notes and tasks, tested with a test lead in a live CRM.
- **Live, not yet seen in real use:** choosing between leads with the same name by their address (tested, but our test CRM has no two leads with the same name).
- **Being improved:** how long a send takes when several recordings are sent at once (a few minutes for two today, because they are carried out one after another), and a way to take an item back after pressing the button.
- **Still to complete before we handle your whole client list:** automatic backups and a retention policy for recordings and lists; a second sign-in factor on the page.
- **In normal operation:** a person (you) approves every change before it reaches your CRM.

## Questions you may have

**Does my recording go to an AI company?** The recording is converted to text on your phone. The AI that reads that text runs on our own hardware, not on a public AI service. Nothing in your CRM is changed except what you approved; the only thing sent earlier is a read-only search for the lead's name.

**Can it contact my clients?** No. It cannot send emails, texts or any message.

**What if I say something that sounds like an instruction, such as "send this to everyone"?** It is treated as text you said, not an order. The step that reads the full text cannot do anything except write a list. The step that can change your CRM is given only the list you approved (which could quote your words) and is bound by the safety check, which does not allow sending messages, deleting records or writing to a lead you did not approve.

**What if I say "Friday" or "in two weeks"?** The AI works out the date from the day you recorded, in your time zone. Software then corrects daylight saving and the time zone, and every date is shown on the card for you to approve before anything is sent.

**Can I take something back after I pressed the button?** Not yet from this page. Changes already in your CRM are edited in your CRM. This is on the list of improvements.
