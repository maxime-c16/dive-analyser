// Development-only UI review sandbox with realistic fixture data.
// Never bundled or exposed in production builds.
import React from 'react'
import { createRoot } from 'react-dom/client'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import Router from '../src/router'
import { AuthProvider } from '../src/contexts/AuthContext'
import { I18nProvider } from '../src/i18n/I18nProvider'
import { api } from '../src/services/api'
import '../src/index.css'
import i18n from '../src/i18n'
import { EVALUATION_FIXTURES } from '../src/services/evaluationApi'

if (!import.meta.env.DEV) {
  throw new Error('UI review sandbox is development-only')
}

const params = new URLSearchParams(location.search)
const lang = params.get('lang') === 'en' ? 'en' : 'fr'
try {
  const existing = JSON.parse(localStorage.getItem('dive-analyser.prefs.v1') || '{}')
  localStorage.setItem('dive-analyser.prefs.v1', JSON.stringify({ ...existing, language: lang }))
} catch {
  localStorage.setItem('dive-analyser.prefs.v1', JSON.stringify({ language: lang }))
}
document.documentElement.lang = lang
void i18n.changeLanguage(lang)

const anon = params.get('anon') === '1'
const admin = params.get('role') === 'admin'
const initialPath = (params.get('path') || (anon ? '/login' : '/dives')) + (location.hash || '')

function posterDataUrl(label: string, accent: string, bg: string): string {
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 360 640">
    <rect width="360" height="640" fill="${bg}"/>
    <rect x="0" y="450" width="360" height="190" fill="#0d171c"/>
    <line x1="0" y1="450" x2="360" y2="450" stroke="${accent}" stroke-opacity="0.35" stroke-width="2"/>
    <rect x="40" y="190" width="120" height="8" rx="4" fill="#3a4c54"/>
    <circle cx="195" cy="145" r="22" fill="${accent}" fill-opacity="0.22" stroke="${accent}" stroke-width="2"/>
    <path d="M185 180 C210 245, 225 320, 215 445" fill="none" stroke="${accent}" stroke-opacity="0.5" stroke-width="3" stroke-dasharray="6 6"/>
    <text x="24" y="54" fill="#edf2f4" font-family="ui-monospace, monospace" font-size="22" font-weight="700" opacity="0.85">${label}</text>
  </svg>`
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`
}

const me = {
  user_id: 101,
  email: 'camille.moreau@club-plongeon.test',
  display_name: 'Camille Moreau',
  handle: 'camille',
  bio: 'Plongeuse 3m et haut-vol · Club de Lyon',
  role: admin ? 'owner' : 'friend',
  is_admin: admin,
  avatar_url: null,
  avatar_hud: 'orbit' as const,
  library_sharing_enabled: true,
  divers: [{ diver_id: 1, access_kind: 'OWNER' }],
  features: { calendar: true, shared_sessions: true },
}

const peers = [
  { user_id: 102, display_name: 'Lucas Bernard', handle: 'lucas', bio: 'Tremplin 3m · Synchro', avatar_url: null, avatar_hud: 'orbit' as const, accessible_dive_count: 42, latest_dive_at: '2026-12-08T18:30:00Z' },
  { user_id: 103, display_name: 'Chloé Martin', handle: 'chloe', bio: 'Plateforme 5m & 7.5m', avatar_url: null, avatar_hud: 'depth' as const, accessible_dive_count: 31, latest_dive_at: '2026-12-07T17:15:00Z' },
  { user_id: 104, display_name: 'Nathan Petit', handle: 'nathan', bio: 'Travail sur les vrilles 5233D', avatar_url: null, avatar_hud: 'reticle' as const, accessible_dive_count: 27, latest_dive_at: '2026-12-06T19:00:00Z' },
  { user_id: 105, display_name: 'Inès Laurent', handle: 'ines', bio: 'Entraînement compétition', avatar_url: null, avatar_hud: 'orbit' as const, accessible_dive_count: 19, latest_dive_at: '2026-12-04T16:45:00Z' },
  { user_id: 106, display_name: 'Théo Girard', handle: 'theo', bio: '1m & 3m', avatar_url: null, avatar_hud: 'orbit' as const, accessible_dive_count: 0, latest_dive_at: null },
]

const attempts = [
  { id: 1001, dive_code: '405C', height: '3m', performance: 'P', performance_numeric: 4, dive_datetime: '2026-12-08T18:12:00', session_id: 50, diver_id: 1, person_name: 'Camille Moreau', is_lineup: false, is_sync: false, platform_type: 'springboard', official_dd: 3.1, video_uuid: 'vid-1001', notes: 'Départ tonique, entrée propre', visibility: 'public', poster_url: posterDataUrl('405C · 3m', '#54beab', '#132026'), thumb_url: posterDataUrl('405C · 3m', '#54beab', '#132026') },
  { id: 1002, dive_code: '205B', height: '3m', performance: 'G', performance_numeric: 3, dive_datetime: '2026-12-08T18:04:00', session_id: 50, diver_id: 1, person_name: 'Camille Moreau', is_lineup: false, is_sync: false, platform_type: 'springboard', official_dd: 3.0, video_uuid: 'vid-1002', notes: 'Ouverture légèrement tardive', visibility: 'public', poster_url: posterDataUrl('205B · 3m', '#54beab', '#111b20'), thumb_url: posterDataUrl('205B · 3m', '#54beab', '#111b20') },
  { id: 1003, dive_code: '107B', height: '3m', performance: 'M', performance_numeric: 2, dive_datetime: '2026-12-08T17:52:00', session_id: 50, diver_id: 1, person_name: 'Camille Moreau', is_lineup: false, is_sync: false, platform_type: 'springboard', official_dd: 3.1, video_uuid: 'vid-1003', notes: 'Appel un peu court', visibility: 'private', poster_url: posterDataUrl('107B · 3m', '#fcd34d', '#161b20'), thumb_url: posterDataUrl('107B · 3m', '#fcd34d', '#161b20') },
  { id: 1004, dive_code: '5233D', height: '3m', performance: 'G', performance_numeric: 3, dive_datetime: '2026-12-06T11:20:00', session_id: 49, diver_id: 1, person_name: 'Camille Moreau', is_lineup: false, is_sync: true, platform_type: 'springboard', official_dd: 2.5, video_uuid: 'vid-1004', notes: 'Bon rythme en synchro avec Lucas', visibility: 'public', poster_url: posterDataUrl('5233D · SYNC', '#34d399', '#122220'), thumb_url: posterDataUrl('5233D · SYNC', '#34d399', '#122220') },
  { id: 1005, dive_code: '305C', height: '3m', performance: 'P', performance_numeric: 4, dive_datetime: '2026-12-06T11:05:00', session_id: 49, diver_id: 1, person_name: 'Camille Moreau', is_lineup: false, is_sync: false, platform_type: 'springboard', official_dd: 3.0, video_uuid: 'vid-1005', notes: 'Belle hauteur', visibility: 'public', poster_url: posterDataUrl('305C · 3m', '#54beab', '#141e24'), thumb_url: posterDataUrl('305C · 3m', '#54beab', '#141e24') },
  { id: 1006, dive_code: '614B', height: '5m', performance: 'B', performance_numeric: 1, dive_datetime: '2026-12-03T19:15:00', session_id: 48, diver_id: 1, person_name: 'Camille Moreau', is_lineup: false, is_sync: false, platform_type: 'platform', official_dd: 2.4, video_uuid: 'vid-1006', notes: 'Trop vite en sortie d’équilibre', visibility: 'private', poster_url: posterDataUrl('614B · 5m', '#fb923c', '#1c1816'), thumb_url: posterDataUrl('614B · 5m', '#fb923c', '#1c1816') },
]

const conversations = [
  {
    id: 1,
    kind: 'direct',
    title: null,
    members: [peers[0]],
    updated_at: '2026-12-09T11:42:00Z',
    unread_count: 2,
    latest: { id: 302, sender_id: 102, sender_name: 'Lucas Bernard', body: 'Ton 405C d’hier était super propre à l’entrée !', created_at: '2026-12-09T11:42:00Z', dive_id: null },
  },
  {
    id: 2,
    kind: 'group',
    title: 'Groupe 3m Compétition',
    members: [peers[0], peers[1], peers[3]],
    updated_at: '2026-12-08T20:15:00Z',
    unread_count: 0,
    latest: { id: 299, sender_id: 103, sender_name: 'Chloé Martin', body: 'On se retrouve à 17h45 au bassin ?', created_at: '2026-12-08T20:15:00Z', dive_id: null },
  },
  {
    id: 3,
    kind: 'direct',
    title: null,
    members: [peers[2]],
    updated_at: '2026-12-06T14:20:00Z',
    unread_count: 0,
    latest: { id: 280, sender_id: 101, sender_name: 'Camille Moreau', body: 'Merci pour les repères sur la vrille.', created_at: '2026-12-06T14:20:00Z', dive_id: null },
  },
]

const threadMessages = [
  { id: 300, conversation_id: 1, sender_id: 101, client_id: 'c1', body: 'J’ai mis les essais de la séance d’hier en ligne.', mentions: [], created_at: '2026-12-09T11:30:00Z', dive: null, receipts: [{ user_id: 102, read_at: '2026-12-09T11:35:00Z' }], reactions: [] },
  { id: 301, conversation_id: 1, sender_id: 102, client_id: 'c2', body: 'Je viens de regarder le 405C et le 205B.', mentions: [], created_at: '2026-12-09T11:40:00Z', dive: null, receipts: [], reactions: [{ user_id: 101, emoji: '❤️' }] },
  { id: 302, conversation_id: 1, sender_id: 102, client_id: 'c3', body: 'Ton 405C d’hier était super propre à l’entrée ! On garde ce repère de sortie pour samedi ?', mentions: [], created_at: '2026-12-09T11:42:00Z', dive: null, receipts: [], reactions: [] },
]

const notificationsList = [
  { id: 501, type: 'new_comment', read_at: null, created_at: '2026-12-09T12:10:00Z', dive_id: 1001, dive_code: '405C', actor_name: 'Lucas Bernard', body: 'Très belle entrée, verticale jusqu’au bout.', title: null },
  { id: 502, type: 'new_video', read_at: null, created_at: '2026-12-08T19:05:00Z', dive_id: 1002, dive_code: '205B', dive_date: '2026-12-08', actor_name: null, body: null, title: null },
  {
    id: 503,
    type: 'calendar_change',
    read_at: '2026-12-08T09:00:00Z',
    created_at: '2026-12-07T18:00:00Z',
    calendar: {
      redacted: false,
      kind: 'change',
      event_title: 'Séance Tremplin 3m',
      calendar_kind: 'group',
      calendar_name: 'Lyon Plongeon',
      venue_name: 'Piscine de Vaise',
      timezone: 'Europe/Paris',
      all_day: false,
      starts_at: '2026-12-10T18:00:00Z',
      start_date: null,
      status: 'confirmed',
      event_cancelled: false,
      occurrence_id: 901,
      url: '/calendar',
      changes: [{ occurrence_id: 901, kinds: ['time_changed'], old_start: '2026-12-10T17:30:00Z', new_start: '2026-12-10T18:00:00Z' }],
      total: 1,
      total_exact: true,
    },
  },
]

const calendarOccurrences = [
  {
    id: 901,
    occurrence_key: 'ev-801-2026-12-10',
    status: 'scheduled',
    is_all_day: false,
    starts_at: '2026-12-10T17:30:00Z',
    ends_at: '2026-12-10T19:30:00Z',
    start_date: null,
    end_date: null,
    venue_name: 'Piscine de Vaise',
    version: 1,
    my_interest: 'interested',
    my_absence_reported: false,
    local_date: '2026-12-10',
    local_end_date: '2026-12-10',
    local_start: '18:30',
    local_end: '20:30',
    imported: false,
    series_date: '2026-12-10',
    detached: false,
    open_access: false,
    event: {
      id: 801,
      calendar_id: 1,
      calendar_kind: 'group',
      club_id: 1,
      event_type: 'training',
      audience: 'group',
      status: 'published',
      title: 'Entraînement Tremplin 3m',
      timezone: 'Europe/Paris',
      version: 1,
      calendar_name: 'Lyon Plongeon',
      training_group_id: 10,
    },
  },
  {
    id: 902,
    occurrence_key: 'ev-802-2026-12-13',
    status: 'scheduled',
    is_all_day: false,
    starts_at: '2026-12-13T08:30:00Z',
    ends_at: '2026-12-13T17:30:00Z',
    start_date: null,
    end_date: null,
    venue_name: 'Centre Nautique Tony Bertrand',
    version: 1,
    my_interest: 'maybe',
    my_absence_reported: false,
    local_date: '2026-12-13',
    local_end_date: '2026-12-13',
    local_start: '09:30',
    local_end: '18:30',
    imported: false,
    series_date: null,
    detached: false,
    open_access: true,
    event: {
      id: 802,
      calendar_id: 2,
      calendar_kind: 'federal',
      club_id: null,
      event_type: 'competition',
      audience: 'community',
      status: 'published',
      title: 'Meeting Régional d’Hiver',
      timezone: 'Europe/Paris',
      version: 1,
      calendar_name: 'FFN Auvergne-Rhône-Alpes',
      training_group_id: null,
    },
  },
  {
    id: 903,
    occurrence_key: 'ev-803-2026-12-16',
    status: 'scheduled',
    is_all_day: false,
    starts_at: '2026-12-16T17:00:00Z',
    ends_at: '2026-12-16T19:00:00Z',
    start_date: null,
    end_date: null,
    venue_name: 'Gymnase Gerland',
    version: 1,
    my_interest: null,
    my_absence_reported: false,
    local_date: '2026-12-16',
    local_end_date: '2026-12-16',
    local_start: '18:00',
    local_end: '20:00',
    imported: false,
    series_date: null,
    detached: false,
    open_access: true,
    event: {
      id: 803,
      calendar_id: 3,
      calendar_kind: 'personal',
      club_id: 1,
      event_type: 'outing',
      audience: 'club',
      status: 'published',
      title: 'Sortie Fosse & Acrobatie',
      timezone: 'Europe/Paris',
      version: 1,
      calendar_name: 'Sorties Club',
      training_group_id: null,
    },
  },
]

const nativeFetch = window.fetch.bind(window)
window.fetch = async (input, init) => {
  const url = String(input)
  if (url === '/api/v1/bootstrap') return new Response(null, { status: 404 })
  if (url.endsWith('/auth/registration-status')) return Response.json({ registration_enabled: true })
  if (url.endsWith('/auth/me')) {
    return anon ? new Response(null, { status: 401 }) : Response.json(me)
  }
  if (url.includes('/updates')) {
    const isEn = (params.get('lang') || 'fr').toLowerCase().startsWith('en')
    return Response.json({
      schema: 1,
      version: '2.4.0',
      frontend_sha: 'dev',
      notes: isEn
        ? [
            { id: 'ui-polish', date: '2026-12-09', title: 'Clearer interface', body: 'Improved readability across the library, evaluations, and account settings.' },
            { id: 'calendar-rsvp', date: '2026-11-28', title: 'Club calendar', body: 'Follow training sessions and competitions for your group.' },
          ]
        : [
            { id: 'ui-polish', date: '2026-12-09', title: 'Interface plus claire', body: 'Meilleure lisibilité sur la bibliothèque, les évaluations et les paramètres.' },
            { id: 'calendar-rsvp', date: '2026-11-28', title: 'Calendrier club', body: 'Suivez les séances d’entraînement et compétitions de votre groupe.' },
          ],
    })
  }
  if (url.includes('/notification-prefs')) {
    return Response.json({ prefs: { new_video: true, video_ready: true, new_comment: true, comment_reply: true, direct_message: true, milestone: true, sync_error: true, guest_activity: false, calendar_invitation: true, calendar_change: true, calendar_reminder: true, calendar_group_reminder: false, calendar_follow: true }, explicit: [] })
  }
  if (url.includes('/notifications')) {
    return Response.json({ items: notificationsList, unread_count: 2, has_more: false })
  }
  if (url.includes('/push-config')) return Response.json({ configured: true, vapid_public_key: 'demo-key' })
  if (url.includes('/push-subscriptions')) return Response.json({ items: [] })
  if (url.includes('/fediverse/settings')) return Response.json({ enabled: false })
  if (url.includes('/messages/conversations')) {
    if (url.endsWith('/receipts')) return new Response(null, { status: 204 })
    if (/\/messages(?:\?|$)/.test(url)) return Response.json({ items: threadMessages, next_before: null })
    if (/conversations\/\d+$/.test(url)) return Response.json(conversations[0])
    return Response.json({ items: conversations, next_before: null })
  }
  if (url.includes('/users/me/score')) {
    return Response.json({
      score: 78,
      provisional: false,
      performance: { mean_score: 7.4, rating_count: 28, points: 42, weight: 50 },
      judging: { evaluated_dives: 19, points: 21, weight: 30 },
      community: { interactions: 34, points: 15, weight: 20 },
    })
  }
  if (url.includes('/users/leaderboard')) {
    return Response.json({
      period: 'week',
      start: '2026-12-03',
      end: '2026-12-09',
      members: [
        { ...peers[0], attempts: 18, sessions: 4, codes: 7, median: 7.8, delta: 0.4, streak_weeks: 6, last_attempt_at: '2026-12-08T18:30:00Z' },
        { ...me, attempts: 15, sessions: 3, codes: 6, median: 7.5, delta: 0.3, streak_weeks: 5, last_attempt_at: '2026-12-08T18:12:00Z' },
        { ...peers[1], attempts: 12, sessions: 3, codes: 5, median: 7.2, delta: 0.1, streak_weeks: 4, last_attempt_at: '2026-12-07T17:15:00Z' },
        { ...peers[2], attempts: 9, sessions: 2, codes: 4, median: 6.8, delta: -0.2, streak_weeks: 2, last_attempt_at: '2026-12-06T19:00:00Z' },
        { ...peers[3], attempts: 7, sessions: 2, codes: 4, median: 7.0, delta: 0.2, streak_weeks: 3, last_attempt_at: '2026-12-04T16:45:00Z' },
      ],
    })
  }
  if (url.includes('/users/directory')) {
    return Response.json({ items: peers, next_after: null, has_more: false, totals: { members: 5, divers: 4, others: 1, recent: 4 } })
  }
  if (/\/users\/\d+\/codes/.test(url)) {
    return Response.json({
      codes: [
        { code: '405C', dive_code: '405C', count: 14, avg_score: 7.6, median: 7.5, best_score: 8.5, trend: 0.4, latest_id: 1001, latest_at: '2026-12-08T18:12:00', heights: ['3m'], ratings: { P: 5, G: 6, M: 3, B: 0, F: 0 }, recent: [6.5, 7.0, 7.5, 8.0, 8.5], spark: [6.5, 7.0, 7.5, 8.0, 8.5] },
      ],
      weeks: [],
      totals: { attempt_count: 42, session_count: 14, first_attempt_at: '2026-06-01T10:00:00Z', last_attempt_at: '2026-12-08T18:30:00Z' },
    })
  }
  if (/\/users\/\d+\/achievements/.test(url) || url.includes('/achievements/me')) {
    return Response.json({
      total: 17,
      items: [
        { key: 'profile_photo', category: 'profile', unlocked: true, seen: true, unlocked_at: '2026-09-12T10:00:00Z', target: 1, progress: 1 },
        { key: 'profile_bio', category: 'profile', unlocked: true, seen: true, unlocked_at: '2026-09-14T10:00:00Z', target: 1, progress: 1 },
        { key: 'first_like', category: 'community', unlocked: true, seen: true, unlocked_at: '2026-10-03T18:00:00Z', target: 1, progress: 1 },
        { key: 'first_comment', category: 'community', unlocked: true, seen: true, unlocked_at: '2026-10-12T18:00:00Z', target: 1, progress: 1 },
        { key: 'first_rating', category: 'jury', unlocked: true, seen: true, unlocked_at: '2026-10-20T12:00:00Z', target: 1, progress: 1 },
        { key: 'ratings_10', category: 'jury', unlocked: true, seen: true, unlocked_at: '2026-11-18T12:00:00Z', target: 10, progress: 10 },
        { key: 'first_share', category: 'dives', unlocked: true, seen: true, unlocked_at: '2026-11-22T12:00:00Z', target: 1, progress: 1 },
      ],
    })
  }
  if (/\/users\/\d+\/dives/.test(url)) return Response.json({ items: attempts, next_before: null })
  if (/\/users\/\d+\/activity/.test(url)) {
    return Response.json({
      items: [
        { id: 1, kind: 'dive', created_at: '2026-12-08T18:12:00Z', dive_id: 1001, dive_code: '405C', height: '3m' },
        { id: 2, kind: 'comment', created_at: '2026-12-08T19:00:00Z', dive_id: 1001, dive_code: '405C', body: 'Belle entrée !' },
      ],
      next_before: null,
    })
  }
  if (/\/users\/\d+$/.test(url)) {
    const id = Number(url.split('/').pop())
    const found = id === 101 ? me : peers.find(p => p.user_id === id) ?? peers[0]
    return Response.json({ ...found, is_self: id === 101, is_admin: false, joined_at: '2026-09-01', divers: [{ id: 1, display_name: found.display_name }], stats: { total_dives: 42, avg_score: 7.6, distinct_codes: 12, sessions: 14, weekly_counts: [2, 4, 3, 5, 6, 4, 7, 5, 6, 8, 5, 7] } })
  }
  if (url.includes('/users?')) {
    return Response.json({ items: peers, next_after: null })
  }
  if (/\/calendar\/events\/\d+/.test(url)) {
    const id = Number(url.match(/\/calendar\/events\/(\d+)/)?.[1])
    const occ = calendarOccurrences.find(o => o.event.id === id) ?? calendarOccurrences[0]
    return Response.json({
      ...occ.event,
      description: 'Séance technique sur tremplin 3m, travail des départs et entrées.',
      venue_name: occ.venue_name,
      venue_address: '50 Av. Sidoine Apollinaire, 69009 Lyon',
      map_url: null,
      organizer_user_id: 102,
      organizer_name: 'Lyon Plongeon',
      my_invitation: null,
      resources: [],
      occurrences: [occ],
      following: true,
      can_edit: false,
      changes: [],
      recurrence: null,
      itinerary: [],
      imported: false,
    })
  }
  if (/\/calendar\/occurrences\/\d+/.test(url)) {
    const id = Number(url.match(/\/calendar\/occurrences\/(\d+)/)?.[1])
    const occ = calendarOccurrences.find(o => o.id === id) ?? calendarOccurrences[0]
    return Response.json({
      ...occ,
      resources: [],
      description: 'Séance technique sur tremplin 3m, travail des départs et entrées.',
      venue_address: '50 Av. Sidoine Apollinaire, 69009 Lyon',
      map_url: null,
      can_edit: false,
      can_report_absence: true,
      following: true,
      my_invitation: null,
      organizer_name: 'Lyon Plongeon',
      changes: [],
      going: {
        interested: 3,
        maybe: 1,
        people: [
          { user_id: 101, display_name: 'Camille Moreau', avatar_url: null, avatar_hud: 'orbit' },
          { user_id: 102, display_name: 'Lucas Bernard', avatar_url: null, avatar_hud: 'orbit' },
          { user_id: 103, display_name: 'Chloé Martin', avatar_url: null, avatar_hud: 'depth' },
        ],
      },
    })
  }
  if (url.includes('/calendar/occurrences')) {
    return Response.json({ items: calendarOccurrences, truncated: false })
  }
  if (url.includes('/calendar/calendars')) {
    return Response.json({ items: [{ id: 1, kind: 'group', name: 'Lyon Plongeon', club_id: 1, training_group_id: 10, following: true, can_publish: false, allowed_audiences: ['group', 'club'] }] })
  }
  if (url.includes('/calendar/my-clubs')) {
    return Response.json({ items: [{ club: { id: 1, slug: 'lyon', name: 'Lyon Plongeon', short_name: 'Lyon', timezone: 'Europe/Paris' }, membership: { id: 1, role: 'member', can_publish: false, can_assign_groups: false, source: 'self' }, group: { id: 10, club_id: 1, slug: '3m', name: 'Tremplin 3m' }, self_declared: false }] })
  }
  if (url.includes('/calendar/openings')) return Response.json({ items: [] })
  if (url.includes('/deposits/claim/peek')) {
    return Response.json({ diver_name: 'Camille Moreau', pending: 4 })
  }
  if (url.includes('/invite/peek') || url.includes('/auth/invite/peek')) {
    return Response.json({ diver_name: 'Camille Moreau', expires_at: '2026-12-20T23:59:59Z' })
  }
  if (url.includes('/auth/signup-clubs')) {
    return Response.json([{ id: 1, name: 'Lyon Plongeon', short_name: 'Lyon' }, { id: 2, name: 'Strasbourg Natation', short_name: 'Strasbourg' }])
  }
  if (url.includes('/activity')) return Response.json({ items: [], next_before: null })
  if (url.includes('/achievements/unseen')) return Response.json({ items: [] })
  if (url.startsWith('/api/')) return Response.json({ items: [], unread_count: 2, total: 0, next_before: null })
  return nativeFetch(input, init)
}

api.defaults.adapter = async config => {
  const url = config.url || ''
  let data: unknown = []
  if (url.includes('/dives/library/facets')) data = { heights: ['1m', '3m', '5m'], partial: false }
  else if (url.endsWith('/dives/library')) data = { items: attempts, next_cursor: null }
  else if (url.includes('/dives/library/codes')) {
    data = {
      generated_at: '2026-12-09T12:00:00Z',
      codes: [
        { dive_code: '405C', analytics: true, attempt_count: 14, scored_count: 14, session_count: 6, average: 7.6, median: 7.5, best: 8.5, success_rate: 86, first_attempt_at: '2026-09-10T18:00:00', last_attempt_at: '2026-12-08T18:12:00', heights: ['3m'], ratings: { P: 5, G: 6, M: 3, B: 0, F: 0 }, trend: { delta: 0.4, recent_count: 5, baseline_count: 9 }, spark: [6.5, 7.0, 7.5, 8.0, 8.5], months: {}, recent: [{ id: 1001, performance: 'P', score: 8.5, dive_datetime: '2026-12-08T18:12:00', height: '3m' }], latest: attempts[0] },
        { dive_code: '205B', analytics: true, attempt_count: 11, scored_count: 11, session_count: 5, average: 7.1, median: 7.0, best: 8.0, success_rate: 73, first_attempt_at: '2026-09-14T18:00:00', last_attempt_at: '2026-12-08T18:04:00', heights: ['3m'], ratings: { P: 2, G: 6, M: 2, B: 1, F: 0 }, trend: { delta: 0.2, recent_count: 4, baseline_count: 7 }, spark: [6.0, 7.0, 7.0, 7.5, 7.5], months: {}, recent: [{ id: 1002, performance: 'G', score: 7.5, dive_datetime: '2026-12-08T18:04:00', height: '3m' }], latest: attempts[1] },
        { dive_code: '305C', analytics: true, attempt_count: 9, scored_count: 9, session_count: 4, average: 7.8, median: 8.0, best: 8.5, success_rate: 89, first_attempt_at: '2026-10-01T18:00:00', last_attempt_at: '2026-12-06T11:05:00', heights: ['3m'], ratings: { P: 4, G: 4, M: 1, B: 0, F: 0 }, trend: { delta: 0.5, recent_count: 4, baseline_count: 5 }, spark: [7.0, 7.5, 8.0, 8.0, 8.5], months: {}, recent: [{ id: 1005, performance: 'P', score: 8.5, dive_datetime: '2026-12-06T11:05:00', height: '3m' }], latest: attempts[4] },
      ],
      activity: {
        current: { attempt_count: 18, session_count: 5, code_count: 6, median: 7.5 },
        previous: { attempt_count: 14, session_count: 4, code_count: 5, median: 7.1 },
        months: [],
        weeks: [
          { start: '2026-11-02', attempt_count: 8, session_count: 2, codes: { '405C': 4, '205B': 4 } },
          { start: '2026-11-09', attempt_count: 12, session_count: 3, codes: { '405C': 5, '205B': 4, '305C': 3 } },
          { start: '2026-11-16', attempt_count: 10, session_count: 2, codes: { '405C': 6, '305C': 4 } },
          { start: '2026-11-23', attempt_count: 15, session_count: 4, codes: { '405C': 7, '205B': 5, '305C': 3 } },
          { start: '2026-11-30', attempt_count: 14, session_count: 3, codes: { '405C': 6, '205B': 4, '305C': 4 } },
          { start: '2026-12-07', attempt_count: 18, session_count: 5, codes: { '405C': 8, '205B': 5, '305C': 5 } },
        ],
      },
    }
  } else if (/\/dives\/\d+$/.test(url)) {
    const id = Number(url.split('/').pop())
    data = attempts.find(a => a.id === id) || attempts[0]
  } else if (url.endsWith('/dives')) data = attempts
  else if (url.endsWith('/divers')) data = [{ id: 1, display_name: 'Camille Moreau', is_primary_user: true }]
  else if (url.includes('/shared-sessions') || url.includes('/session-videos')) data = { items: [], next_cursor: null }
  else if (url.includes('/deposits/pending')) data = { items: [], total: 0 }
  else if (url.includes('/triage/summary')) data = { pending_count: 0 }
  else if (url.endsWith('/evaluations/overview')) {
    data = {
      today: {
        date: '2026-12-09',
        resets_at: new Date(Date.now() + 5 * 3600 * 1000).toISOString(),
        daily: { stack_id: 1, daily: true, total: 3, judged: 3, skipped: 0, remaining: 0 },
        resume: null,
        judged_today: 3,
        votes: [
          { dive_id: 1001, score_half_steps: 16, panel_mean: 7.8, diver: 'Lucas Bernard', dive_code: '405C', height: '3m' },
          { dive_id: 1002, score_half_steps: 14, panel_mean: 7.2, diver: 'Chloé Martin', dive_code: '205B', height: '5m' },
          { dive_id: 1003, score_half_steps: 15, panel_mean: 7.5, diver: 'Nathan Petit', dive_code: '305C', height: '3m' },
        ],
      },
      requests_pending: 2,
      judged_total: 19,
      judge: { compared: 14, bias: 0.1, streak: 5 },
    }
  } else if (url.includes('/evaluations/mine')) {
    data = {
      items: [
        {
          request_id: 51,
          dive_id: 1001,
          active: true,
          prompt: 'Noter la hauteur et l’entrée',
          created_at: '2026-12-08T18:20:00Z',
          updated_at: '2026-12-08T18:20:00Z',
          rating_count: 4,
          mean_score: 7.8,
          dive: { id: 1001, dive_code: '405C', height: '3m', platform_type: 'springboard', dive_datetime: '2026-12-08T18:12:00', video_uuid: 'vid-1001', poster_url: attempts[0].poster_url, thumb_url: attempts[0].thumb_url },
        },
      ],
      total: 1,
      offset: 0,
      limit: 10,
    }
  } else if (url.includes('/evaluations/automatic/mine')) {
    data = {
      items: [
        { dive_id: 1001, dive_code: '405C', height: '3m', dive_datetime: '2026-12-08T18:12:00', mean_score: 7.8, rating_count: 4, excluded: false, video_uuid: 'vid-1001', poster_url: attempts[0].poster_url, thumb_url: attempts[0].thumb_url },
        { dive_id: 1002, dive_code: '205B', height: '3m', dive_datetime: '2026-12-08T18:04:00', mean_score: 7.0, rating_count: 3, excluded: false, video_uuid: 'vid-1002', poster_url: attempts[1].poster_url, thumb_url: attempts[1].thumb_url },
      ],
      total: 2,
      offset: 0,
      limit: 20,
    }
  } else if (url.includes('/evaluations/my-ratings')) {
    data = {
      items: [
        { id: 1, request_id: 51, dive_id: 1001, score_half_steps: 16, panel_mean: 7.8, created_at: '2026-12-09T10:15:00Z', comment: 'Propre sur le départ', dive: { id: 1001, dive_code: '405C', height: '3m', owner_display_name: 'Lucas Bernard' } },
      ],
      total: 1,
      offset: 0,
      limit: 10,
    }
  } else if (url.includes('/evaluations/') && url.endsWith('/queue')) {
    data = { ...EVALUATION_FIXTURES.queueBatch, has_more: false, items: [EVALUATION_FIXTURES.queueBatch.items[0]] }
  } else if (url.includes('/social')) {
    data = { liked: true, like_count: 5, comment_count: 2 }
  } else if (url.includes('/comments')) {
    data = { items: [], next_before: null }
  } else if (url.includes('/media/')) {
    data = { status: 'ready', can_request: false, available_renditions: ['poster'] }
  } else if (url.includes('/session-preferences')) {
    data = { enabled: true }
  } else if (url.includes('/deposits/claim/peek')) {
    data = { diver_name: 'Camille Moreau', pending: 4 }
  } else if (url.includes('/invite/peek') || url.includes('/auth/invite/peek')) {
    data = { diver_name: 'Camille Moreau', expires_at: '2026-12-20T23:59:59Z' }
  } else if (url.includes('/deposits/email-preference')) {
    data = { enabled: true }
  }
  return { data, status: 200, statusText: 'OK', headers: {}, config }
}

const router = createMemoryRouter(
  [{ path: '*', element: <Router /> }],
  { initialEntries: [initialPath], future: { v7_relativeSplatPath: true } },
)
Object.assign(window, { uiReviewRouter: router })

createRoot(document.getElementById('root')!).render(
  <I18nProvider>
    <AuthProvider>
      <RouterProvider router={router} future={{ v7_startTransition: true }} />
    </AuthProvider>
  </I18nProvider>
)
