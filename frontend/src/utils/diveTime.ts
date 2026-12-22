import { parseISO } from 'date-fns'

/**
 * A server timestamp as a point in time. Dive times are stored in UTC and most
 * routes send them without a zone, which `parseISO` and `new Date` read as
 * local: a 11:23 dive in Paris showed 10:23. Plain dates stay plain dates.
 */
export function diveTime(value: string): Date {
  return parseISO(/T\d/.test(value) && !/(?:Z|[+-]\d\d(?::?\d\d)?)$/i.test(value) ? `${value}Z` : value)
}
