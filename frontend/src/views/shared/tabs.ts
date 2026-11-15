/**
 * Keyboard model of an ARIA tab list (Req 12.1, 14.9). Left and Right wrap around the list, Home
 * and End go to the first and last tab. Returns the index to focus, or `null` for other keys.
 */
export function nextTabIndex(current: number, key: string, count: number): number | null {
  if (count <= 0) return null;
  switch (key) {
    case 'ArrowRight':
      return (current + 1) % count;
    case 'ArrowLeft':
      return (current - 1 + count) % count;
    case 'Home':
      return 0;
    case 'End':
      return count - 1;
    default:
      return null;
  }
}
