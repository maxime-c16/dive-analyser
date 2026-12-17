import { useEffect, useRef } from 'react';
import { useAuth } from '../contexts/AuthContext';
import { warmNavigationData } from '../services/navigationData';
import { canPrefetch } from '../utils/canPrefetch';

export { canPrefetch };

export function useNavigationIntent(path: string, load?: () => Promise<unknown>) {
  const { user } = useAuth();
  const timer = useRef<ReturnType<typeof setTimeout>>();
  const cancel = () => { clearTimeout(timer.current); };
  useEffect(() => cancel, [path]);
  const warm = () => {
    cancel();
    if (!user || !canPrefetch() || window.location.pathname === path) return;
    void load?.().catch(() => {});
    warmNavigationData(path, user.divers?.length ? 'self' : 'all');
  };
  const schedule = () => { cancel(); timer.current = setTimeout(warm, 120); };
  return {
    onMouseEnter: schedule,
    onMouseLeave: cancel,
    onFocus: schedule,
    onBlur: cancel,
    onPointerDown: warm,
  };
}
