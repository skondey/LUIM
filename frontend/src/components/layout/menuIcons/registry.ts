/**
 * Menu_Icon registry: one glyph and one Brand_Kit fill per Sidebar navigation item (Req 14.1, 14.2).
 *
 * `scripts/check-menu-icons.mjs` (CI) reads this file as text. Keep its format:
 *  - one `import { XGlyph } from './glyphs/<name>';` line per glyph (<name> is the CREDITS.json `icon`);
 *  - one registry entry per line between the `menu-icons:registry` markers, written as
 *    `'<nav-item-id>': { glyph: XGlyph, fill: ['<brand key>', '<brand key>'] },`.
 * The checker fails on any line inside the markers it cannot parse.
 */
import type { BrandColorKey } from './brandTokens';
import { DashboardGlyph } from './glyphs/dashboard';
import { MicrophoneGlyph } from './glyphs/microphone';
import { PadlockGlyph } from './glyphs/padlock';
import { PencilGlyph } from './glyphs/pencil';
import { PlusCircleGlyph } from './glyphs/plus-circle';
import { PulseGlyph } from './glyphs/pulse';
import { ShieldCheckGlyph } from './glyphs/shield-check';
import type { GlyphComponent } from './glyphs/types';
import { UploadTrayGlyph } from './glyphs/upload-tray';
import { UserGlyph } from './glyphs/user';
import { VoiceUserGlyph } from './glyphs/voice-user';

/** Stable ids for Sidebar navigation items; `NavItem.id` in navigation.ts uses these. */
export const NAV_ITEM_IDS = [
  'courses-dashboard',
  'new-program',
  'runs',
  'consent',
  'upload-recording',
  'record-microphone',
  'voice-profiles',
  'edit-program',
  'my-profile',
  'account-security',
] as const;

export type NavItemId = (typeof NAV_ITEM_IDS)[number];

export interface MenuIconSpec {
  glyph: GlyphComponent;
  /** Gradient stops as Brand_Kit colour keys, evenly spaced, top-left to bottom-right. One key = flat fill. */
  fill: readonly [BrandColorKey, ...BrandColorKey[]];
}

export const MENU_ICONS: Readonly<Record<NavItemId, MenuIconSpec>> = {
  // menu-icons:registry:start
  'courses-dashboard': { glyph: DashboardGlyph, fill: ['colors.accent', 'logo_colors.gold'] },
  'new-program': { glyph: PlusCircleGlyph, fill: ['subject_themes.science.accent', 'subject_themes.health.accent_2'] },
  'runs': { glyph: PulseGlyph, fill: ['subject_themes.technology.accent', 'subject_themes.science.accent_2'] },
  'consent': { glyph: ShieldCheckGlyph, fill: ['subject_themes.mathematics.accent', 'subject_themes.psychology.accent_2'] },
  'upload-recording': { glyph: UploadTrayGlyph, fill: ['subject_themes.language.accent_2', 'subject_themes.technology.accent'] },
  'record-microphone': { glyph: MicrophoneGlyph, fill: ['subject_themes.arts.accent', 'subject_themes.trades.accent'] },
  'voice-profiles': { glyph: VoiceUserGlyph, fill: ['subject_themes.engineering.accent', 'subject_themes.arts.accent_2'] },
  'edit-program': { glyph: PencilGlyph, fill: ['subject_themes.trades.accent_2', 'subject_themes.trades.accent'] },
  'my-profile': { glyph: UserGlyph, fill: ['subject_themes.law.accent_2', 'logo_colors.gold'] },
  'account-security': { glyph: PadlockGlyph, fill: ['subject_themes.science.accent', 'subject_themes.science.accent_2'] },
  // menu-icons:registry:end
};

export function isNavItemId(value: string): value is NavItemId {
  return (NAV_ITEM_IDS as readonly string[]).includes(value);
}
