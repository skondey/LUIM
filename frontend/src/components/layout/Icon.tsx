/**
 * Small inline stroke icons (24x24, currentColor) so the UI needs no icon dependency.
 * Decorative by default (aria-hidden); pass `title` to expose a label.
 */
export type IconName =
  | 'grid'
  | 'plus'
  | 'activity'
  | 'shield'
  | 'upload'
  | 'mic'
  | 'users'
  | 'edit'
  | 'user'
  | 'key'
  | 'logout'
  | 'menu'
  | 'close'
  | 'book'
  | 'target'
  | 'layers'
  | 'palette'
  | 'wallet'
  | 'check'
  | 'sparkle'
  | 'bell'
  | 'search'
  | 'chevron-left'
  | 'chevron-right';

const PATHS: Record<IconName, string[]> = {
  bell: ['M6 16v-5a6 6 0 1112 0v5l2 2H4z', 'M10 20a2 2 0 004 0'],
  search: ['M11 4a7 7 0 110 14 7 7 0 010-14z', 'M20 20l-4.2-4.2'],
  'chevron-left': ['M15 6l-6 6 6 6'],
  'chevron-right': ['M9 6l6 6-6 6'],
  grid: ['M4 4h7v7H4z', 'M13 4h7v7h-7z', 'M4 13h7v7H4z', 'M13 13h7v7h-7z'],
  plus: ['M12 5v14', 'M5 12h14'],
  activity: ['M3 12h4l3-8 4 16 3-8h4'],
  shield: ['M12 3l8 3v6c0 4.5-3.4 8.3-8 9-4.6-.7-8-4.5-8-9V6z', 'M9 12l2 2 4-4'],
  upload: ['M12 16V4', 'M7 9l5-5 5 5', 'M4 16v3a1 1 0 001 1h14a1 1 0 001-1v-3'],
  mic: ['M12 3a3 3 0 00-3 3v6a3 3 0 006 0V6a3 3 0 00-3-3z', 'M5 11a7 7 0 0014 0', 'M12 18v3'],
  users: [
    'M16 20v-1a4 4 0 00-4-4H7a4 4 0 00-4 4v1',
    'M9.5 11a3.5 3.5 0 100-7 3.5 3.5 0 000 7z',
    'M21 20v-1a4 4 0 00-3-3.9',
    'M15.5 4.2a3.5 3.5 0 010 6.6',
  ],
  edit: ['M4 20h4L19 9l-4-4L4 16z', 'M13.5 6.5l4 4'],
  user: ['M12 12a4 4 0 100-8 4 4 0 000 8z', 'M4 20a8 8 0 0116 0'],
  key: ['M14.5 9.5a4.5 4.5 0 11-9 0 4.5 4.5 0 019 0z', 'M13.2 12.8L20 19.5', 'M17 16.5l2-2'],
  logout: ['M15 4h4a1 1 0 011 1v14a1 1 0 01-1 1h-4', 'M10 16l-4-4 4-4', 'M6 12h10'],
  menu: ['M4 6h16', 'M4 12h16', 'M4 18h16'],
  close: ['M6 6l12 12', 'M18 6L6 18'],
  book: ['M4 5a2 2 0 012-2h13v16H6a2 2 0 00-2 2z', 'M4 19V5', 'M8 7h7'],
  target: ['M12 21a9 9 0 100-18 9 9 0 000 18z', 'M12 16a4 4 0 100-8 4 4 0 000 8z', 'M12 12h.01'],
  layers: ['M12 3l9 5-9 5-9-5z', 'M3 13l9 5 9-5'],
  palette: [
    'M12 3a9 9 0 000 18c1 0 1.5-.7 1.5-1.5 0-.9-.7-1.3-.7-2.2 0-1 .8-1.8 1.8-1.8H17a4 4 0 004-4c0-4.7-4-8.5-9-8.5z',
    'M7.5 11.5h.01',
    'M10 7.5h.01',
    'M14.5 7.5h.01',
  ],
  wallet: ['M4 7a2 2 0 012-2h12v4', 'M4 7v10a2 2 0 002 2h14V9H6a2 2 0 01-2-2z', 'M16 14h.01'],
  check: ['M5 12l4 4 10-10'],
  sparkle: ['M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z', 'M19 17l.8 2.2L22 20l-2.2.8L19 23l-.8-2.2L16 20l2.2-.8z'],
};

export default function Icon({
  name,
  className = 'h-5 w-5',
  title,
}: {
  name: IconName;
  className?: string;
  title?: string;
}) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      className={className}
      aria-hidden={title ? undefined : true}
      role={title ? 'img' : undefined}
      focusable="false"
    >
      {title && <title>{title}</title>}
      {PATHS[name].map((d) => (
        <path key={d} d={d} />
      ))}
    </svg>
  );
}
