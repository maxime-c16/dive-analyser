export function canPrefetch() {
  const connection = (navigator as Navigator & {
    connection?: { saveData?: boolean; effectiveType?: string };
  }).connection;
  return navigator.onLine !== false && !connection?.saveData &&
    !['slow-2g', '2g'].includes(connection?.effectiveType ?? '');
}
