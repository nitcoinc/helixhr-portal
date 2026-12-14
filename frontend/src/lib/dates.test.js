import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  addCalendarDays,
  calendarDateOf,
  calendarDaysBetween,
  configureCalendar,
  dateTileParts,
  formatDate,
  formatDateRange,
  formatDateTime,
  formatDayMonth,
  formatLongDate,
  formatTime,
  isCalendarDate,
  isDueBy,
  mondayOf,
  resetCalendar,
  today,
  todayInZone,
  weekBounds,
} from './dates'

// P2-U2 / P2-R5 / P2-AE3. Characterization of the one local-calendar rule
// the whole portal has to agree on:
//
//   * a date-only string ("2026-09-03") is a calendar value. It is the
//     third of September in every timezone, on every host, forever. It is
//     never an instant, so it is never converted.
//   * a true timestamp ("2026-09-03 18:47:46.417663") is a wall-clock
//     reading in the *site's* timezone -- that is what Frappe stores --
//     and is rendered in the *authenticated user's* timezone.
//   * "today" and the Monday..Sunday week come from the authoritative user
//     timezone the server sent in the portal bootstrap, never from the
//     browser's own zone.
//
// The host's TZ is deliberately moved around inside these tests: every
// assertion below must hold identically in Kolkata, New York and Los
// Angeles, because the browser's zone is not an input to any of it.
const HOST_ZONES = ['Asia/Kolkata', 'America/New_York', 'America/Los_Angeles']
// Rendering stays browser-locale in production (the India and US offices
// each want their own day/month order), so these tests pin one locale and
// assert the *calendar*, not the copy. Copy is the design system's business.
const LOCALE = 'en-GB'
const originalTZ = process.env.TZ

function withHostZone(zone, fn) {
  process.env.TZ = zone
  try {
    fn()
  } finally {
    process.env.TZ = originalTZ
  }
}

beforeEach(() => resetCalendar())
afterEach(() => {
  process.env.TZ = originalTZ
  resetCalendar()
})

describe('date-only values are calendar values (P2-R5)', () => {
  it('renders the same day whatever the host and user zones are', () => {
    for (const hostZone of HOST_ZONES) {
      withHostZone(hostZone, () => {
        for (const userZone of HOST_ZONES) {
          configureCalendar({
            timeZone: userZone,
            systemTimeZone: 'Asia/Kolkata',
            locale: LOCALE,
          })
          expect(formatDate('2026-09-03'), `${hostZone}/${userZone}`).toBe('3 Sept 2026')
          // 1 Jan is the value that shifts to 31 Dec of the previous year
          // the moment a date-only string is parsed as UTC midnight and
          // read back in a negative offset.
          expect(formatDate('2026-01-01'), `${hostZone}/${userZone}`).toBe('1 Jan 2026')
        }
      })
    }
  })

  it('keeps a leave range on its own dates', () => {
    configureCalendar({
      timeZone: 'America/Los_Angeles',
      systemTimeZone: 'Asia/Kolkata',
      locale: LOCALE,
    })
    expect(formatDateRange('2026-09-01', '2026-09-07')).toBe('1 Sept – 7 Sept 2026')
    expect(formatDateRange('2026-09-03', '2026-09-03')).toBe('3 Sept 2026')
    expect(formatDateRange('2025-12-29', '2026-01-04')).toBe('29 Dec 2025 – 4 Jan 2026')
  })

  it('recognises the two shapes Frappe sends', () => {
    expect(isCalendarDate('2026-09-03')).toBe(true)
    expect(isCalendarDate('2026-09-03 18:47:46.417663')).toBe(false)
    expect(isCalendarDate('')).toBe(false)
    expect(isCalendarDate(null)).toBe(false)
  })

  // P3-U9: the one date tile, shared by Leave, Payslips, Holidays and Team.
  it('splits the date tile off the string, never through a Date', () => {
    for (const hostZone of HOST_ZONES) {
      withHostZone(hostZone, () => {
        // The two values that move a day west or east of Greenwich when a
        // date-only string is parsed as an instant.
        expect(dateTileParts('2026-01-01'), hostZone).toEqual({
          year: '2026',
          month: 'JAN',
          day: '1',
        })
        expect(dateTileParts('2026-12-31'), hostZone).toEqual({
          year: '2026',
          month: 'DEC',
          day: '31',
        })
      })
    }
    // The day loses its padding (the tile is one big numeral), the month
    // does not become one.
    expect(dateTileParts('2026-09-08')).toEqual({ year: '2026', month: 'SEP', day: '8' })
  })

  it('has no tile for a value that is not a calendar date', () => {
    expect(dateTileParts('2026-09-03 18:47:46.417663')).toBeNull()
    expect(dateTileParts('')).toBeNull()
    expect(dateTileParts(null)).toBeNull()
    expect(dateTileParts(undefined)).toBeNull()
  })
})

describe('week boundaries are Monday..Sunday calendar arithmetic (P2-R5)', () => {
  it('anchors every day of a week on the same Monday', () => {
    // 2026-09-07 is a Monday.
    const week = ['2026-09-07', '2026-09-08', '2026-09-11', '2026-09-13']
    for (const day of week) {
      expect(mondayOf(day), day).toBe('2026-09-07')
    }
    // Sunday belongs to the week that started six days earlier, not to the
    // one starting tomorrow. This is the Sunday/Monday boundary in AE3.
    expect(mondayOf('2026-09-06')).toBe('2026-08-31')
    expect(weekBounds('2026-09-06')).toEqual({ start: '2026-08-31', end: '2026-09-06' })
    expect(weekBounds('2026-09-07')).toEqual({ start: '2026-09-07', end: '2026-09-13' })
  })

  it('crosses month and year ends', () => {
    expect(weekBounds('2026-01-01')).toEqual({ start: '2025-12-29', end: '2026-01-04' })
    expect(addCalendarDays('2026-02-28', 1)).toBe('2026-03-01')
    expect(addCalendarDays('2024-02-28', 1)).toBe('2024-02-29')
    expect(addCalendarDays('2026-03-01', -1)).toBe('2026-02-28')
  })

  it('counts whole calendar days between two dates', () => {
    expect(calendarDaysBetween('2026-11-01', '2026-11-01')).toBe(0)
    expect(calendarDaysBetween('2026-10-26', '2026-11-02')).toBe(7) // US DST ends in between
    expect(calendarDaysBetween('2027-03-01', '2027-05-31')).toBe(91)
    expect(calendarDaysBetween('2026-03-01', '2026-02-28')).toBe(-1)
    expect(calendarDaysBetween('nope', '2026-03-01')).toBeNaN()
  })

  it('does not depend on the host timezone', () => {
    for (const hostZone of HOST_ZONES) {
      withHostZone(hostZone, () => {
        expect(mondayOf('2026-09-06'), hostZone).toBe('2026-08-31')
        expect(addCalendarDays('2026-09-06', 1), hostZone).toBe('2026-09-07')
      })
    }
  })

  it('spans a DST change without losing or gaining a day', () => {
    // US DST ends 2026-11-01; that week must still be seven calendar days.
    expect(weekBounds('2026-11-01')).toEqual({ start: '2026-10-26', end: '2026-11-01' })
    expect(addCalendarDays('2026-11-01', -1)).toBe('2026-10-31')
    // and starts 2026-03-08.
    expect(weekBounds('2026-03-08')).toEqual({ start: '2026-03-02', end: '2026-03-08' })
  })
})

describe('"today" comes from the authoritative user timezone (P2-AE3)', () => {
  // 2026-09-06 18:40 UTC. Already Monday 7 September in Kolkata, still
  // Sunday 6 September in New York and Los Angeles -- the exact instant
  // where a browser-derived "today" puts an employee in the wrong week.
  const INSTANT = Date.UTC(2026, 8, 6, 18, 40, 0)

  it('disagrees between zones exactly where the calendar does', () => {
    expect(todayInZone('Asia/Kolkata', INSTANT)).toBe('2026-09-07')
    expect(todayInZone('America/New_York', INSTANT)).toBe('2026-09-06')
    expect(todayInZone('America/Los_Angeles', INSTANT)).toBe('2026-09-06')
  })

  it('puts each user in the week their own calendar says', () => {
    expect(weekBounds(todayInZone('Asia/Kolkata', INSTANT)).start).toBe('2026-09-07')
    expect(weekBounds(todayInZone('America/New_York', INSTANT)).start).toBe('2026-08-31')
  })

  it('crosses midnight, not the host midnight', () => {
    // 2026-09-06 04:30 UTC: past midnight in Kolkata (10:00), still the
    // 5th in both American zones.
    const midnightish = Date.UTC(2026, 8, 6, 4, 30, 0)
    withHostZone('Asia/Kolkata', () => {
      expect(todayInZone('America/Los_Angeles', midnightish)).toBe('2026-09-05')
    })
    withHostZone('America/Los_Angeles', () => {
      expect(todayInZone('Asia/Kolkata', midnightish)).toBe('2026-09-06')
    })
  })

  it('uses the bootstrap value the server sent when one is configured', () => {
    configureCalendar({
      timeZone: 'America/New_York',
      systemTimeZone: 'Asia/Kolkata',
      locale: LOCALE,
    })
    expect(todayInZone(undefined, INSTANT)).toBe('2026-09-06')
  })
})

// The bootstrap runs once per hard *load*, and the portal ships a
// `display: standalone` manifest -- an installed app is backgrounded and
// resumed, not reloaded. A tab opened on Sunday night and reopened on Monday
// morning kept answering "Sunday": /timesheet opened last week and the
// employee booked Monday's hours into it, while `get_dashboard` (which calls
// `user_today()` live) disagreed with every screen.
describe('the bootstrap "today" expires at the user\'s midnight', () => {
  const ZONE = 'Asia/Kolkata'
  // 22:00 IST on Sunday 6 September 2026.
  const SUNDAY_NIGHT = Date.UTC(2026, 8, 6, 16, 30, 0)
  // 08:00 IST on Monday 7 September, same tab, never reloaded.
  const MONDAY_MORNING = Date.UTC(2026, 8, 7, 2, 30, 0)

  afterEach(() => vi.useRealTimers())

  function boot() {
    configureCalendar({ timeZone: ZONE, systemTimeZone: ZONE, today: '2026-09-06' })
  }

  it('prefers the server value while it is still today', () => {
    vi.useFakeTimers()
    vi.setSystemTime(SUNDAY_NIGHT)
    boot()
    expect(today()).toBe('2026-09-06')
  })

  it('follows the clock past midnight without a reload', () => {
    vi.useFakeTimers()
    vi.setSystemTime(SUNDAY_NIGHT)
    boot()
    expect(today()).toBe('2026-09-06')

    vi.setSystemTime(MONDAY_MORNING)
    expect(today()).toBe('2026-09-07')
    // ...and the week moves with it, which is the defect this is about.
    expect(weekBounds(today()).start).toBe('2026-09-07')
  })

  it('ignores a browser clock that is merely behind the server', () => {
    vi.useFakeTimers()
    // 23:30 on the 5th in Kolkata: the browser is half an hour behind the
    // server's own answer. Skew is exactly what the cached value absorbs.
    vi.setSystemTime(Date.UTC(2026, 8, 5, 18, 0, 0))
    boot()
    expect(today()).toBe('2026-09-06')
  })
})

describe('timestamps are instants, rendered in the user timezone (P2-R5)', () => {
  it('reads a naive Frappe timestamp as site wall-clock time', () => {
    // Stored by a site running on Asia/Kolkata: 18:47 IST is 13:17 UTC,
    // which is 09:17 in New York on the same calendar day.
    configureCalendar({
      timeZone: 'Asia/Kolkata',
      systemTimeZone: 'Asia/Kolkata',
      locale: LOCALE,
    })
    expect(formatTime('2026-09-03 18:47:46.417663')).toBe('18:47')

    configureCalendar({
      timeZone: 'America/New_York',
      systemTimeZone: 'Asia/Kolkata',
      locale: LOCALE,
    })
    expect(formatTime('2026-09-03 18:47:46.417663')).toBe('9:17')
    expect(formatDate('2026-09-03 18:47:46.417663')).toBe('3 Sept 2026')
  })

  it('moves the day when the instant belongs to another day for that user', () => {
    // 01:30 IST on the 4th is 16:00 on the 3rd in Los Angeles.
    configureCalendar({
      timeZone: 'America/Los_Angeles',
      systemTimeZone: 'Asia/Kolkata',
      locale: LOCALE,
    })
    expect(formatDate('2026-09-04 01:30:00')).toBe('3 Sept 2026')
  })

  it('names the user-calendar day of an instant, and leaves a date alone', () => {
    configureCalendar({ timeZone: 'America/Los_Angeles', systemTimeZone: 'Asia/Kolkata' })
    expect(calendarDateOf('2026-09-04 01:30:00')).toBe('2026-09-03')
    expect(calendarDateOf('2026-09-04')).toBe('2026-09-04')
    expect(calendarDateOf('not a date')).toBeNull()
  })

  it('does not read the host timezone', () => {
    for (const hostZone of HOST_ZONES) {
      withHostZone(hostZone, () => {
        configureCalendar({
      timeZone: 'America/New_York',
      systemTimeZone: 'Asia/Kolkata',
      locale: LOCALE,
    })
        expect(formatTime('2026-09-03 18:47:46.417663'), hostZone).toBe('9:17')
      })
    }
  })

  it('labels Today and Yesterday against the user calendar, not the host one', () => {
    // The clock is pinned as well as the bootstrap value: "today" expires
    // once the user's zone has moved past it, so a bootstrap date in the
    // real past is *not* today and must not be labelled as one.
    vi.useFakeTimers()
    vi.setSystemTime(Date.UTC(2026, 8, 3, 20, 0, 0)) // 16:00 in New York
    configureCalendar({
      timeZone: 'America/New_York',
      systemTimeZone: 'Asia/Kolkata',
      today: '2026-09-03',
      locale: LOCALE,
    })
    // 2026-09-04 01:30 IST == 2026-09-03 16:00 in New York.
    expect(formatDateTime('2026-09-04 01:30:00')).toBe('Today, 16:00')
    expect(formatDateTime('2026-09-03 01:30:00')).toBe('Yesterday, 16:00')
    expect(formatDateTime('2026-08-20 01:30:00')).toBe('19 Aug, 16:00')
    expect(formatDateTime('2025-08-20 01:30:00')).toBe('19 Aug 2025, 16:00')
    vi.useRealTimers()
  })

  it('survives a DST transition in the user zone', () => {
    configureCalendar({ timeZone: 'America/New_York', systemTimeZone: 'UTC', locale: LOCALE })
    // 2026-03-08 06:59 UTC is 01:59 EST; 07:00 UTC is 03:00 EDT.
    expect(formatTime('2026-03-08 06:59:00')).toBe('1:59')
    expect(formatTime('2026-03-08 07:00:00')).toBe('3:00')
    // And the site side of the conversion honours DST too.
    configureCalendar({ timeZone: 'UTC', systemTimeZone: 'America/New_York', locale: LOCALE })
    expect(formatTime('2026-03-08 01:59:00')).toBe('6:59')
    expect(formatTime('2026-03-08 03:00:00')).toBe('7:00')
  })
})

describe('a day and a month, with no year to render (P4-R14)', () => {
  it('renders the day and the month and nothing else', () => {
    configureCalendar({ timeZone: 'UTC', systemTimeZone: 'UTC', locale: LOCALE })
    expect(formatDayMonth(9, 9)).toBe('9 Sept')
    expect(formatDayMonth(1, 1)).toBe('1 Jan')
    // The celebrations projection carries no birth year (P4-KTD14), so no
    // year may appear on screen either -- including the one this function
    // uses internally to make a valid instant.
    expect(formatDayMonth(9, 9)).not.toMatch(/\d{4}/)
  })

  it('does not shift a day west of Greenwich', () => {
    for (const hostZone of HOST_ZONES) {
      withHostZone(hostZone, () => {
        configureCalendar({ timeZone: 'America/Los_Angeles', systemTimeZone: 'UTC', locale: LOCALE })
        expect(formatDayMonth(1, 1), hostZone).toBe('1 Jan')
      })
    }
  })

  it('renders nothing for a day or month that is not one', () => {
    configureCalendar({ timeZone: 'UTC', systemTimeZone: 'UTC', locale: LOCALE })
    expect(formatDayMonth(13, 1)).toBe('')
    expect(formatDayMonth(0, 1)).toBe('')
    expect(formatDayMonth(1, 0)).toBe('')
    expect(formatDayMonth(1, 32)).toBe('')
    expect(formatDayMonth(undefined, undefined)).toBe('')
    expect(formatDayMonth('9', '9')).toBe('9 Sept')
  })
})

describe('unusable input falls back instead of showing nothing', () => {
  it('returns the raw value it could not parse', () => {
    expect(formatDate('not a date')).toBe('not a date')
    expect(formatDate(null)).toBe('')
    expect(formatTime(undefined)).toBe('')
    expect(formatDateRange('2026-09-01', null)).toBe('2026-09-01')
  })

  it('falls back to the browser zone until the bootstrap arrives', () => {
    withHostZone('America/New_York', () => {
      resetCalendar()
      // No configureCalendar call: the module must still produce a usable
      // answer rather than throwing before the portal bootstrap resolves,
      // and a date-only value still must not shift a day in a negative
      // offset -- whatever the host locale spells the month.
      expect(formatDate('2026-01-01')).toMatch(/\b1\b/)
      expect(formatDate('2026-01-01')).toMatch(/2026/)
      expect(todayInZone('Asia/Kolkata')).toMatch(/^\d{4}-\d{2}-\d{2}$/)
    })
  })
})

// Plan 2026-10-22-001 U5. A leaving applies by the company's calendar, not
// HR's: an HR user in New York on the evening of the 23rd is already on the
// 24th in a Kolkata company, and a leaving dated the 24th applies now.
describe('isDueBy uses the company today when the server sent one', () => {
  afterEach(() => vi.useRealTimers())

  it('decides by the company today, not the user today', () => {
    vi.useFakeTimers()
    vi.setSystemTime(Date.UTC(2026, 9, 23, 22, 0, 0)) // 18:00 New York, 03:30 on the 24th in Kolkata
    configureCalendar({ timeZone: 'America/New_York', systemTimeZone: 'Asia/Kolkata' })
    expect(today()).toBe('2026-10-23')
    expect(isDueBy('2026-10-24', '2026-10-24')).toBe(true)
    expect(isDueBy('2026-10-24')).toBe(false)
    // ...and the other way round: a company still on the 23rd while HR is not.
    expect(isDueBy('2026-10-23', '2026-10-22')).toBe(false)
  })

  it('falls back to the user today, and an empty date is never due', () => {
    vi.useFakeTimers()
    vi.setSystemTime(Date.UTC(2026, 9, 23, 12, 0, 0))
    configureCalendar({ timeZone: 'Asia/Kolkata', systemTimeZone: 'Asia/Kolkata' })
    expect(isDueBy('2026-10-23', null)).toBe(true)
    expect(isDueBy('2026-10-24', undefined)).toBe(false)
    expect(isDueBy('', '2026-10-24')).toBe(false)
  })
})

describe('the long date is the calendar date, whatever the host zone', () => {
  afterEach(() => vi.useRealTimers())

  it("renders the user zone's today, not the host's", () => {
    vi.useFakeTimers()
    vi.setSystemTime(Date.UTC(2026, 11, 13, 20, 0, 0)) // still the 13th in UTC, 01:30 on the 14th in Kolkata
    configureCalendar({ timeZone: 'Asia/Kolkata', locale: LOCALE })
    for (const zone of HOST_ZONES) {
      withHostZone(zone, () => {
        expect(formatLongDate(today())).toMatch(/^Monday,? 14 December$/)
      })
    }
  })

  it('names the weekday of the calendar date and falls back on a non-date', () => {
    configureCalendar({ locale: LOCALE })
    expect(formatLongDate('2026-09-03')).toMatch(/^Thursday,? 3 September$/)
    expect(formatLongDate('soon')).toBe('soon')
    expect(formatLongDate(null)).toBe('')
  })
})
