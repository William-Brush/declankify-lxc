# Apply: payload to Lofty

The rules for the **apply** step. You get a `payload.json` that has already been checked (shape, dates, time-zone offsets) and the memo id. You find the lead in Lofty and write the changes through the Lofty MCP tools. You never edit the payload: if something in it looks wrong, leave that part out and say so in the report.

Field names below come from two sources. **Checked against the Lofty MCP tool schema on 2026-11-29 (`tools/list`):** `manage_tasks` `create` (every field, its required/optional status and its allowed values) and `manage_leads` `add_note` (`lead_id`, `fields.content`, `fields.isPin`). **Not declared by the tool schema, taken from Lofty's published API reference (checked 2026-11-27) and not yet confirmed live:** the `fields` of `manage_leads` `update` and `update_property` (the tool declares `fields` as a free-form object for them). The tool's own input schema, which you can see, wins if it differs. Where this file says *unconfirmed*, the call has not yet been run against Lofty: do it as written, and report exactly what Lofty answered.

## Tools you may have

Read (never change anything): `search_leads`, `search_lead_activities`, `search_tasks`.
Write: `manage_leads` with action `update`, `update_property` or `add_note`; `manage_tasks` with action `create`.

You will not have, and must not look for: `create` or `trash` on leads, `assign`, any delete, `send_message`, `notify_agent`, bulk actions, webhooks. A guard on the server blocks them even if asked. Which leads you may write to is also set by that guard. A blocked call is final: report it.

Send every lead id as a **string**, for example `"100001"`. Lofty ids are 64-bit numbers and can lose digits as plain numbers.

## Order of work

1. **Find the lead.** `search_leads` with `filters: {key: "<firstname> <lastname>"}` (free text; with one name only, search that name). Pass **only** `filters.key`, and make the key exactly the payload's first name and last name with one space between them (with one name only, that name): no email, phone, street or title. Any other argument (`limit`, `sort`, `cursor`, `scope`, a second filter) or any other key stops the guard from confirming the lead, and every write is then refused. If the tool's schema names the free-text filter differently, use its name.
   - If the run's first message has a line `CONFIRMED LEAD ID: <id>`, the client chose that lead on the review page from several with this name. Search by name exactly as above anyway. If the result contains a lead whose `leadId` is that id, use that id and no other, even when the result holds several leads. If it is not in the result, **stop and write nothing**: report `no unique lead match` and say the chosen lead was not found.
   - Otherwise, exactly one match: use its `leadId`.
   - None, or more than one: **stop. Write nothing.** Report `no unique lead match`, with the name searched and how many leads came back. Never create a lead.
2. **Read before writing.** `search_leads` with `ids: ["<leadId>"]` for the lead's current phones, emails and properties. `search_lead_activities` (notes) for this lead.
3. **Check this memo was not already applied.** If any existing note or task contains `[memo <memo_id>]`, stop and report `already applied`. This is what makes a re-run safe.
4. **Write**, in this order, each only if the payload has something for it:
   1. Lead details.
   2. Properties.
   3. The note.
   4. The reminders.
5. **Report** (below).

## Payload to calls

### `lead`

Only fill what Lofty does not already hold. Never overwrite a value that is there.

| Payload | Lofty | Notes |
|---|---|---|
| `firstname`, `lastname` | `manage_leads` `update`: `fields.firstName`, `fields.lastName` | Normally not needed: you found the lead by this name. Only set a field the lead lacks (for example a missing last name). 30 characters each. **If the payload has only one name (`lastname` is `null`), never set either name:** that one name may be the lead's last name, and the server's guard refuses the call. |
| `phonenumber` | `update`: `fields.phones: ["<number>"]` | Only if the lead has no phone. Otherwise add the new number to the note instead. *Unconfirmed:* whether `phones` replaces or adds. That is why existing values are read first and never overwritten. |
| `email` | `update`: `fields.emails: ["<email>"]` | Same rule. |
| `address` | `update_property`: `fields: {streetAddress: "<address>", mailAddress: true}` | A mailing address. Skip if the lead already has one. |

Which argument carries the lead id (from the tool schema, 2026-11-29): `update` and `update_property` take `ids: ["<leadId>"]`; `add_note` takes `lead_id: "<leadId>"`. If Lofty still rejects the call, its error names the argument it wants: retry once with that, and report it.

### `properties`

| `agent_representation` | What to do |
|---|---|
| `sell` | `update_property`: `fields.streetAddress` ← `address`; `price` ← `value` (whole dollars, if stated); `bedrooms` ← `bd`; `bathrooms` ← `bth`; `squareFeet` ← `sqft`; `propertyType` ← `style` **only if** it is one of `Single Family Home`, `Multi-Family`, `Condo`, `Townhouse`, `Mobile Home`, `Manufactured Home`, `Vacant Land`, `Commercial`; `note` ← `description`. Anything with no Lofty field (`daysonmarket`, a `style` outside the list) goes into the memo note instead. Do not set an `id`: Lofty merges a property with the same address. |
| `buy` | **Do not write a property or an inquiry in this version.** Lofty's inquiry call sets what the lead is searching for and may replace what is there. Put the buy-side property in the memo note, in the agent's own words only: `<address>: <description>`, or just `<description>` when there is no address. Add no words of your own: the memo may say only that he showed someone a house, not that they want to buy it, so never write "interested in buying" unless the payload's words say so. Nothing to write when both are `null`. *Decision pending with the agent:* whether buy-side addresses should become inquiries. |

### `notes`

One `manage_leads` `add_note`: `fields.content` ← the payload `notes` text, then a space and `[memo <memo_id>]`; `fields.isPin: false`. Lofty keeps 2,000 characters and silently drops the rest: if the text is longer, split it into several notes, each ending with the tag. If there is a buy-side line or a value that had no field (above), append it to this note. No `notes` and nothing to append: no note.

### `reminders`

One `manage_tasks` `create` per reminder. Do not pass `kind`: it defaults to a task, and a guard on the server refuses the call if it is there. Use `fields.type: "Other"`, `fields.content` ← the `title`, a blank line, then `From the memo: "<message>"`, then ` [memo <memo_id>]` at the very end, `fields.leadId` ← the lead id (string), `fields.endAt` ← `timedueby` exactly as given (it already carries the time-zone offset), `fields.assignedRole: "Agent"`. `endAt` is the deadline. Lofty has one text field, `content`, and no separate title or due-date field, so the title is its first line and the pasted words follow it.

### `review_notes`

Never send them to Lofty. They go to the real estate agent's review queue, not the CRM.

## Report

Your last message is one JSON object and nothing else:

```json
{
  "memo_id": "RR-20261125-0930-482913",
  "lead_id": "100001",
  "result": "applied | partial | nothing_applied",
  "applied": ["update_property 1245 Broadway Avenue South", "add_note", "create_task 2026-10-16T18:00:00-07:00"],
  "skipped": ["phone: lead already has one, added to note"],
  "blocked_or_failed": ["manage_tasks.create: <the exact error text>"],
  "notes_for_review": ["anything the agent should look at"]
}
```

Report what happened, not what you meant to do. If a call failed, say so and stop that item; do not retry more than once. If you stopped before writing anything, `result` is `nothing_applied` and `blocked_or_failed` says why.
