import { useEffect, useRef, useState } from 'react'
import { Check } from 'lucide-react'

/** The result of an action: shown above the navigation, gone after a few seconds.
 * The live region stays mounted so its text is announced; pointing at or
 * focusing the message keeps it on screen. */
export default function Toast({ message, onDone }: { message: string; onDone: () => void }) {
  // Pointer and keyboard hold it separately: leaving one keeps the other's hold.
  const [hover, setHover] = useState(false)
  const [focus, setFocus] = useState(false)
  const held = hover || focus
  const done = useRef(onDone)
  done.current = onDone
  useEffect(() => {
    if (!message || held) return
    const timer = window.setTimeout(() => done.current(), 5000)
    return () => window.clearTimeout(timer)
  }, [message, held])
  useEffect(() => { if (!message) { setHover(false); setFocus(false) } }, [message])
  return <div role="status" className="ws-toast-region">
    {message && <p className="ws-toast" tabIndex={0} onMouseEnter={() => setHover(true)} onMouseLeave={() => setHover(false)}
      onFocus={() => setFocus(true)} onBlur={() => setFocus(false)}><Check size={17} aria-hidden />{message}</p>}
  </div>
}
