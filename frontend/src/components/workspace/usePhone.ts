import { useEffect, useState } from 'react'

/** True below the tablet breakpoint, where sections open as their own screen. */
export default function usePhone() {
  const query = '(max-width: 767px)'
  const [phone, setPhone] = useState(() => !!window.matchMedia?.(query).matches)
  useEffect(() => {
    const media = window.matchMedia?.(query)
    if (!media?.addEventListener) return
    const update = () => setPhone(media.matches)
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [])
  return phone
}
