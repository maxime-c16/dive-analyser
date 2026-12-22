import { expect, it } from 'vitest'
import i18n from '../i18n'
import { notificationText } from './notificationText'
const fr = i18n.getFixedT('fr')
it('localizes known automatic titles while retaining dive identity', () => {
  expect(notificationText({ type:'new_video', title:'New video synced', body:'101B · 1m' }, fr)).toEqual({ title:'Nouvelle vidéo synchronisée', body:'101B · 1m' })
  expect(notificationText({ type:'new_video', title:'New videos synced', body:'2 new clips synced' }, fr).body).toBe('2 nouveaux extraits synchronisés')
})
it('localizes a known message template while preserving the sender name', () => {
  expect(notificationText({ type:'direct_message', title:'New message', body:'Sasa & Loïs sent you a message.' }, fr)).toEqual({ title:'Nouveau message', body:'Sasa & Loïs vous a envoyé un message.' })
})
it('localizes uploads by a clubmate and milestones', () => {
  expect(notificationText({ type:'new_video', title:'New video from Zoé', body:'101B · 3m' }, fr)).toEqual({ title:'Nouvelle vidéo de Zoé', body:'101B · 3m' })
  expect(notificationText({ type:'milestone', title:'New milestone', body:'A new milestone was detected' }, fr)).toEqual({ title:'Nouvelle étape', body:'Une nouvelle étape a été détectée' })
  expect(notificationText({ type:'milestone', title:'New milestone', body:'3 new milestones detected' }, fr).body).toBe('3 nouvelles étapes détectées')
})
it('keeps custom and unknown payload text intact', () => {
  const custom = { type:'new_video' as const, title:'My special caption', body:'New video synced' }
  expect(notificationText(custom, fr)).toEqual({ title:custom.title, body:custom.body })
  expect(notificationText({ type:'direct_message', title:'New message', body:'Custom message excerpt' }, fr).body).toBe('Custom message excerpt')
})

it('localizes a detection start alert with the provisional scan duration', () => {
  const alert = notificationText({
    type: 'session_detection', title: 'session_detection:started', body: null,
    detection: { outcome: 'started', count: 0, date: '2026-12-03', eta_minutes: 15 },
  }, i18n.getFixedT('en'), 'en')
  expect(alert.title).toBe('Dive detection started')
  expect(alert.body).toContain('Allow about 15 min for scanning')
})

it('says how many clips DiverID already sorted when triage is ready', () => {
  const alert = notificationText({
    type: 'session_detection', title: 'session_detection:ready', body: null,
    detection: { outcome: 'ready', count: 31, date: null, sorted: 12 },
  }, fr)
  expect(alert.body).toBe('31 plongeons à trier · 12 déjà classés par DiverID')
  expect(notificationText({
    type: 'session_detection', title: 'session_detection:ready', body: null,
    detection: { outcome: 'ready', count: 0, date: null, sorted: 2 },
  }, fr).body).toBe('2 déjà classés par DiverID')
})
