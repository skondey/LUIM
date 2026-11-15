import type { InspirationTopic } from './topics';

/**
 * Inspiration_Topic cards. The glyph is decorative. The tint comes from the branding data and
 * colours a small swatch only, so the label keeps its contrast on the panel.
 */
export default function IdeaCards({
  topics,
  onSelect,
}: {
  topics: readonly InspirationTopic[];
  onSelect: (label: string) => void;
}) {
  return (
    <ul className="grid gap-3 tablet:grid-cols-2 laptop:grid-cols-3 desktop:grid-cols-4">
      {topics.map((topic, index) => (
        <li key={`${index}-${topic.label}`}>
          <button
            type="button"
            onClick={() => onSelect(topic.label)}
            className="card-interactive flex h-full w-full items-center gap-3 text-left"
          >
            <span
              aria-hidden="true"
              className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-chrome text-lg text-accent"
              style={topic.tint ? { backgroundColor: topic.tint } : undefined}
            >
              {topic.glyph}
            </span>
            <span className="min-w-0">
              <span className="block font-semibold text-fg">{topic.label}</span>
              <span className="block text-xs text-muted">Lessons · Demos · Labs</span>
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}
