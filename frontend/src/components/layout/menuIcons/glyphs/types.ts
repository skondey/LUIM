import type { ReactElement } from 'react';

/**
 * A Menu_Icon glyph: SVG shapes drawn on a 24 x 24 grid with no colour or stroke attributes.
 * MenuIcon wraps the shapes in a `<g>` that sets the stroke colour and weight, so every glyph
 * shares one stroke weight (Req 14.3).
 */
export type GlyphComponent = () => ReactElement;
