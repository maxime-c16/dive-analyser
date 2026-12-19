import { useEffect, useRef, useState } from 'react'
import type { LucideIcon } from 'lucide-react'

/** Section navigation shared by Community, Admin and the admin account page. */
export default function WorkspaceTabs<T extends string>({ label, items, value, onChange, className = '' }: {
  label: string
  /** `badge` is a count of things waiting in that section. */
  items: ReadonlyArray<{ id: T; label: string; icon: LucideIcon; badge?: number; badgeLabel?: string }>
  value: T | null
  onChange: (value: T) => void
  className?: string
}) {
  const nav = useRef<HTMLElement>(null)
  // Which edges hide more tabs, so a faded edge says the row scrolls.
  const [more, setMore] = useState('')
  const measure = () => {
    const el = nav.current
    if (!el) return
    const start = el.scrollLeft > 4
    const end = el.scrollLeft + el.clientWidth < el.scrollWidth - 4
    setMore(start && end ? 'both' : start ? 'start' : end ? 'end' : '')
  }
  useEffect(() => {
    // Bring the current tab into view inside the row, never scrolling the page.
    const el = nav.current
    const current = el?.querySelector<HTMLElement>('[aria-current]')
    if (el && current && el.scrollWidth > el.clientWidth) el.scrollLeft = current.offsetLeft - (el.clientWidth - current.offsetWidth) / 2
    measure()
  // Labels change width with the language, so measure again when they do.
  }, [value, items.map(item => item.label).join('|')])
  useEffect(() => {
    window.addEventListener('resize', measure)
    return () => window.removeEventListener('resize', measure)
  }, [])
  return <nav ref={nav} aria-label={label} className={`workspace-tabs ${className}`} data-more={more || undefined} onScroll={measure}>
    {items.map(({ id, label: text, icon: Icon, badge, badgeLabel }) => (
      <button type="button" key={id} aria-current={value === id ? 'page' : undefined}
        onClick={() => { if (value !== id) onChange(id) }}>
        <Icon size={21} strokeWidth={value === id ? 2.2 : 1.75} aria-hidden />{text}
        {!!badge && <span className="ws-tab-badge"><span aria-hidden="true">{badge}</span><span className="sr-only">{`, ${badgeLabel ?? badge}`}</span></span>}
      </button>
    ))}
  </nav>
}
