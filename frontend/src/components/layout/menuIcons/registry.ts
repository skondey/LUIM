/**
 * Menu_Icon registry: one glyph and one fill per Sidebar navigation item (Req 14.1, 14.2, design Part F).
 *
 * `scripts/check-menu-icons.mjs` (CI) reads this file as text. Keep its format:
 *  - one `import { XGlyph } from './glyphs/<name>';` line per glyph (<name> is the CREDITS.json `icon`);
 *  - one registry entry per line between the `menu-icons:registry` markers, written as
 *    `'<nav-item-id>': { glyph: XGlyph, fill: ['<brand key>', '<brand key>'] },`.
 * The checker fails on any line inside the markers it cannot parse.
 *
 * Fills use three Brand_Kit keys: `colors.accent`, `subject_themes.default.accent_2` and
 * `colors.text_on_dark`. Within one Sidebar section every item uses a different single key or
 * two-stop combination of them, so no two tiles in a section look the same.
 */
import type { BrandColorKey } from './brandTokens';
import { AwardGlyph } from './glyphs/award';
import { BookmarkGlyph } from './glyphs/bookmark';
import { CompassGlyph } from './glyphs/compass';
import { GearGlyph } from './glyphs/gear';
import { HomeGlyph } from './glyphs/home';
import { MicrophoneGlyph } from './glyphs/microphone';
import { PadlockGlyph } from './glyphs/padlock';
import { PaletteGlyph } from './glyphs/palette';
import { PencilGlyph } from './glyphs/pencil';
import { PulseGlyph } from './glyphs/pulse';
import { ShieldCheckGlyph } from './glyphs/shield-check';
import { SparkleGlyph } from './glyphs/sparkle';
import { StackGlyph } from './glyphs/stack';
import type { GlyphComponent } from './glyphs/types';
import { UploadTrayGlyph } from './glyphs/upload-tray';
import { VoiceUserGlyph } from './glyphs/voice-user';

/** Sidebar navigation item ids that have a Menu_Icon. */
export const NAV_ITEM_IDS = [
  'home',
  'create-course',
  'my-learning',
  'explore',
  'certificates',
  'saved',
  'settings',
  'runs',
  'consent',
  'upload-recording',
  'record-microphone',
  'voice-profiles',
  'edit-program',
  'admin-console',
  'org-branding',
] as const;

export type NavItemId = (typeof NAV_ITEM_IDS)[number];

export interface MenuIconSpec {
  glyph: GlyphComponent;
  /** Gradient stops as Brand_Kit colour keys, evenly spaced, top-left to bottom-right. One key = flat fill. */
  fill: readonly [BrandColorKey, ...BrandColorKey[]];
}

export const MENU_ICONS: Readonly<Record<NavItemId, MenuIconSpec>> = {
  // menu-icons:registry:start
  'home': { glyph: HomeGlyph, fill: ['colors.accent'] },
  'create-course': { glyph: SparkleGlyph, fill: ['subject_themes.default.accent_2'] },
  'my-learning': { glyph: StackGlyph, fill: ['colors.text_on_dark'] },
  'explore': { glyph: CompassGlyph, fill: ['colors.accent', 'subject_themes.default.accent_2'] },
  'certificates': { glyph: AwardGlyph, fill: ['subject_themes.default.accent_2', 'colors.accent'] },
  'saved': { glyph: BookmarkGlyph, fill: ['colors.accent', 'colors.text_on_dark'] },
  'settings': { glyph: GearGlyph, fill: ['colors.text_on_dark', 'colors.accent'] },
  'runs': { glyph: PulseGlyph, fill: ['subject_themes.default.accent_2'] },
  'consent': { glyph: ShieldCheckGlyph, fill: ['colors.text_on_dark'] },
  'upload-recording': { glyph: UploadTrayGlyph, fill: ['colors.accent', 'subject_themes.default.accent_2'] },
  'record-microphone': { glyph: MicrophoneGlyph, fill: ['subject_themes.default.accent_2', 'colors.text_on_dark'] },
  'voice-profiles': { glyph: VoiceUserGlyph, fill: ['colors.text_on_dark', 'subject_themes.default.accent_2'] },
  'edit-program': { glyph: PencilGlyph, fill: ['subject_themes.default.accent_2', 'colors.accent'] },
  'admin-console': { glyph: PadlockGlyph, fill: ['colors.accent'] },
  'org-branding': { glyph: PaletteGlyph, fill: ['colors.accent', 'colors.text_on_dark'] },
  // menu-icons:registry:end
};

export function isNavItemId(value: string): value is NavItemId {
  return (NAV_ITEM_IDS as readonly string[]).includes(value);
}
