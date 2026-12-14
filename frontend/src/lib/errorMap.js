// Plain-English translations for the most common Frappe/HRMS leave
// validation messages (R15, docs/design-system.md). Anything that doesn't
// match falls back to Frappe's own message with HTML tags stripped, so an
// unmapped error is still readable rather than a raw markup blob.
//
// P2-U5 widened where this is used: it now also translates the refusals from
// `helixhr.api.get_leave_day_count` and `helixhr.api.withdraw_my_leave`.
// Those are written as plain sentences already, so they fall through the
// fallback unchanged and deliberately have no pattern of their own -- a
// mapping table that restates its own strings is a second place for them to
// drift.

const PATTERNS = [
  // `^(?!warning)`: HRMS also says this as a non-fatal orange *warning* for a
  // leave type that allows a negative balance (plan 2026-11-06-001). Only the
  // throw means the person is short. The name loses a trailing full stop,
  // which `</strong>.` leaves behind once the tags are gone.
  {
    test: /^(?!\s*warning\b).*insufficient leave balance for leave type\s*:?\s*"?([^"<]+)"?/i,
    message: (m) => `You do not have enough ${m[1].trim().replace(/\s*\.$/, '')} for these dates.`,
  },
  {
    test: /leave application .*already exists|overlaps? with|has already applied for .* between/i,
    message: () => 'You already have a leave request that overlaps these dates.',
  },
  // HRMS `validate_attendance`: Present or Work From Home attendance already
  // covers a day of this leave, typically from an approved Attendance Request.
  {
    test: /attendance for employee .* is already marked/i,
    message: () =>
      "Attendance is already marked for these dates, so this leave can't go ahead. Withdraw or reject it.",
  },
  {
    test: /application period cannot be across two allocation records/i,
    message: () => 'These dates cross two leave years. Split the request into two.',
  },
  {
    test: /application period cannot be outside leave allocation period/i,
    message: () => 'These dates are outside your current leave year.',
  },
  {
    test: /there is no leave period/i,
    message: () => 'There is no leave calendar set up for these dates. Ask HR.',
  },
  // U2 / R5: HRMS's max_continuous_days_allowed refusal links the leave type
  // and may append "Reference: ..." links to the chained requests.
  {
    test: /leave of type .*? cannot be longer than\s*(\d+(?:\.\d+)?)/i,
    message: (m) => `This leave type allows at most ${Number(m[1])} days in one request.`,
  },
  {
    test: /total leave days is 0/i,
    message: () => 'This request has zero days. Check your start and end dates.',
  },
  {
    test: /half day date should be/i,
    message: () => 'The half-day date must fall within your leave dates.',
  },
  {
    test: /to date cannot be less than from date|to date .*before .*from date/i,
    message: () => 'The end date must be on or after the start date.',
  },
  {
    test: /cannot be before .*joining date/i,
    message: () => "You can't request leave from before your joining date.",
  },
  {
    test: /employee .*not active|not associated with any leave approver/i,
    message: () => "There's a setup issue with your leave approver. Ask HR.",
  },
  // HR Settings' leave_approver_mandatory_in_leave_application (P2-U1 step
  // 3). apply_for_leave refuses before the document exists, so this is the
  // second line of defence -- a direct caller, or an approver unset between
  // the form loading and Send.
  {
    test: /leave approver.*mandatory/i,
    message: () =>
      "You don't have a leave approver yet, so this can't be sent. Ask HR to set one.",
  },
  {
    test: /leave type is mandatory|please select a leave type/i,
    message: () => 'Pick a leave type first.',
  },
  // P4-U4 / P4-R1, P4-R4, P4-KTD5. The three refusals `act_on_approval`
  // added are already plain sentences, so they are mapped to *themselves*
  // rather than reworded. They earn a pattern anyway, unlike the P2-U5
  // refusals above: HRMS wraps a throw raised inside `apply_workflow` in
  // its own markup and prefixes it, so the sentence can arrive glued to
  // something else, and matching on it is what gets the plain line back.
  {
    test: /isn't something you can do to this request/i,
    message: () => "That isn't something you can do to this request.",
  },
  {
    test: /say why before rejecting this/i,
    message: () => 'Say why before rejecting this.',
  },
  {
    test: /some of those days now have attendance/i,
    message: () => 'Some of those days now have attendance; send this to HR instead.',
  },
]

/**
 * One plain sentence out of whatever shape Frappe put a refusal in (P3-U6
 * step 0).
 *
 * Three shapes reach here, and two of them are not strings:
 *
 *   * a plain sentence -- the portal's own refusals;
 *   * HTML -- `frappe.throw` with `frappe.bold()` and `get_link_to_form()`,
 *     which is how HRMS reports an overlapping Attendance Request;
 *   * a **list of lists** -- `frappe.msgprint(..., as_table=True)`, which is
 *     how HRMS reports "no attendance records to create". frappe-ui hands
 *     that array straight through as `error.messages[0]`, so rendering it
 *     printed a JSON blob, and stripping its tags after a naive join glued
 *     the cells into one unreadable word ("3 SeptemberHolidaySkip").
 *
 * Cells are joined with a middot and rows with a full stop, so a table
 * arrives as sentences a person can read.
 */
export function toPlainMessage(value) {
  if (Array.isArray(value)) {
    return joinRows(
      value.map((row) =>
        Array.isArray(row) ? joinCells(row.map(toPlainMessage)) : toPlainMessage(row),
      ),
    )
  }
  const text = String(value ?? '')
  // A table or a list arrives as markup, and its separators live in the
  // tags: split on the row and cell boundaries *before* stripping, so the
  // separators survive and an empty trailing cell or row disappears instead
  // of leaving punctuation behind. A plain sentence takes neither branch, so
  // one that simply ends in a full stop is never rewritten.
  if (/<(?:td|th|tr|li|br)\b/i.test(text)) {
    return joinRows(
      text
        .split(/<\/(?:tr|li)>|<br\s*\/?>/i)
        .map((row) => joinCells(row.split(/<\/(?:td|th)>/i).map(stripTags))),
    )
  }
  return collapse(stripTags(text))
}

function stripTags(text) {
  return text.replace(/<[^>]*>/g, ' ')
}

function collapse(text) {
  return text.replace(/\s+/g, ' ').trim()
}

function joinCells(cells) {
  return cells.map(collapse).filter(Boolean).join(' · ')
}

function joinRows(rows) {
  return rows
    .map((row) => collapse(row).replace(/\.$/, ''))
    .filter(Boolean)
    .join('. ')
}

/** What a portal action says when the failure carries no sentence of its own
 * -- a network drop, a gateway timeout, anything that never reached a Frappe
 * `throw`. Exported so every action says the same thing: an error line that
 * resolves to '' renders as nothing at all, which is how "Send" came to fail
 * silently on Attendance requests (P3-U9). */
export const FALLBACK_ERROR = 'Something went wrong. Please try again.'

const WARNING = /^\s*warning\b/i

/** The one plain sentence for a raw Frappe error (an Error thrown by
 * apiRequest, with `.messages` and/or `.message`), for every portal action.
 *
 * `.messages` holds every message of the request in order, and frappe-ui
 * drops each one's indicator on the way. A `frappe.throw` ends the request,
 * so the refusal is the last message; anything before it was a msgprint.
 * HRMS's "Warning: Insufficient leave balance" is one of those, and it comes
 * first on every request for a leave type that allows a negative balance --
 * reading `messages[0]` showed it in place of the real refusal (plan
 * 2026-11-06-001). Warnings only speak when nothing else did. No leave
 * patterns here: ERPNext's timesheet "overlaps with" would read as a leave
 * clash. With no messages it reads `.message` (plan 2026-12-14-1949 KTD3),
 * except on a TypeError: that is how `fetch` rejects a network drop ("Failed
 * to fetch", "Load failed"), and how frappe-ui's `frappeRequest` fails on a
 * non-JSON gateway page (it reads `error.exc` off an unparsed body). Either
 * way the wording is the browser's, not ours. Nor on a server answer (it has
 * `.response`): frappe-ui's `.message` there is "<url> <exc_type> <error>".
 * `fallback` is what the action says when the failure carries no sentence of
 * its own. */
export function toPlainError(error, fallback = FALLBACK_ERROR) {
  const messages = (error?.messages ?? []).map(toPlainMessage).filter(Boolean)
  const refusals = messages.filter((m) => !WARNING.test(m))
  const chosen = refusals.at(-1) ?? messages.at(-1)
  // frappe-ui puts "<url> <exc_type> <error>" in `.message` of a server answer
  // (it has `.response`); that is a debug line, never a sentence to show.
  const own =
    error instanceof TypeError || error?.response
      ? ''
      : (error?.message ?? (typeof error === 'string' ? error : ''))
  // `<b>X</b>.` strips to "X ." -- close the gap before punctuation.
  return (chosen ?? toPlainMessage(own)).replace(/\s+([.,;:])/g, '$1') || fallback
}

export function toPlainLeaveError(error) {
  const raw = toPlainError(error, '')
  for (const { test, message } of PATTERNS) {
    const match = raw.match(test)
    if (match) return message(match)
  }
  return raw || FALLBACK_ERROR
}
