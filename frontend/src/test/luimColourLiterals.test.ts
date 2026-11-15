import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, relative, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const SELF = fileURLToPath(import.meta.url);
const SRC = join(dirname(SELF), '..');

const CODE_FILE = /\.(?:tsx?|jsx?|mjs|cjs)$/;
const TARGET_DIRS = [join(SRC, 'advisor'), join(SRC, 'views', 'course-outline')];
const TARGET_FILES = [
  join(SRC, 'views', 'create', 'options.ts'),
  join(SRC, 'courses', 'QuizView.tsx'),
  join(SRC, 'assistant', 'Panel.tsx'),
  join(SRC, 'pages', 'newCourse', 'CourseOptionsFields.tsx'),
];

/** Raw CSS colour syntaxes are forbidden; semantic Brand_Colours classes remain valid. */
const HEX_LITERAL = /#[0-9a-f]{3,8}\b/gi;
const FUNCTION_LITERAL = /\b(?:rgba?|hsla?)\s*\(/gi;

// Named colours are only literals when assigned to a CSS colour property or SVG colour attribute.
// This deliberately does not inspect token class names such as `text-fg` or `bg-accent`.
const NAMED_COLOUR_LITERAL = new RegExp(
  String.raw`(?:\b(?:color|background(?:-color|Color)?|border(?:-color|Color)?|outline(?:-color|Color)?|fill|stroke)\s*(?::|=)\s*["']?)(?:aliceblue|antiquewhite|aqua|aquamarine|azure|beige|bisque|black|blue|brown|burlywood|cadetblue|chartreuse|chocolate|coral|cornflowerblue|cornsilk|crimson|cyan|darkblue|darkcyan|darkgoldenrod|darkgray|darkgreen|darkgrey|darkkhaki|darkmagenta|darkolivegreen|darkorange|darkred|darksalmon|darkseagreen|darkslateblue|darkslategray|darkslategrey|darkturquoise|darkviolet|deeppink|deepskyblue|dimgray|dimgrey|dodgerblue|firebrick|floralwhite|forestgreen|fuchsia|gainsboro|ghostwhite|gold|goldenrod|gray|green|greenyellow|grey|honeydew|hotpink|indianred|indigo|ivory|khaki|lavender|lavenderblush|lawngreen|lemonchiffon|lightblue|lightcoral|lightcyan|lightgoldenrodyellow|lightgray|lightgreen|lightgrey|lightpink|lightsalmon|lightseagreen|lightskyblue|lightslategray|lightslategrey|lightsteelblue|lightyellow|lime|limegreen|linen|magenta|maroon|mediumaquamarine|mediumblue|mediumorchid|mediumpurple|mediumseagreen|mediumslateblue|mediumspringgreen|mediumturquoise|mediumvioletred|midnightblue|mintcream|mistyrose|moccasin|navajowhite|navy|oldlace|olive|olivedrab|orange|orangered|orchid|palegoldenrod|palegreen|paleturquoise|palevioletred|papayawhip|peachpuff|peru|pink|plum|powderblue|purple|rebeccapurple|red|rosybrown|royalblue|saddlebrown|salmon|sandybrown|seagreen|seashell|sienna|silver|skyblue|slateblue|slategray|slategrey|snow|springgreen|steelblue|tan|teal|thistle|tomato|transparent|turquoise|violet|wheat|white|whitesmoke|yellow|yellowgreen)\b`,
  'gi',
);

function filesUnder(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? filesUnder(path) : [path];
  });
}

function targetFiles(): string[] {
  return [
    ...TARGET_DIRS.flatMap(filesUnder),
    ...TARGET_FILES,
  ].filter((path, index, paths) => paths.indexOf(path) === index && CODE_FILE.test(path) && path !== SELF);
}

function matches(path: string, pattern: RegExp): string[] {
  const text = readFileSync(path, 'utf8');
  return Array.from(text.matchAll(pattern), (match) => {
    const line = text.slice(0, match.index ?? 0).split(/\r?\n/).length;
    return `${relative(SRC, path).split(sep).join('/')} :${line} ${match[0]}`;
  });
}

describe('Luim feature colour literals', () => {
  // Feature: luim-advisor-and-course-creation, Requirement 10.1
  it('uses Brand_Colours token classes instead of raw colour literals', () => {
    const files = targetFiles();
    expect(files.length).toBeGreaterThan(0);

    const offenders = files.flatMap((path) => [
      ...matches(path, HEX_LITERAL),
      ...matches(path, FUNCTION_LITERAL),
      ...matches(path, NAMED_COLOUR_LITERAL),
    ]);

    expect(offenders).toEqual([]);
  });
});
