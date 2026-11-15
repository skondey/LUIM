import { ICON_GLYPHS } from '../../branding/defaults';
import { bundledImageUrl } from '../../branding/bundled';
import { FIELDS, FIELD_KIND, isColour } from '../../branding/fields';
import { FONT_FAMILIES } from '../../branding/fonts';
import { presentedAsset } from '../../branding/snapshot';
import { codePoints, normalise } from '../../branding/text';
import { isRecord } from '../../branding/util';
import {
  ASSET_ACCEPT,
  FIELD_HINTS,
  FIELD_LABELS,
  SOURCE_TEXT,
  addItem,
  moveItem,
  removeItem,
  replaceItem,
  summaryOf,
  type EditorMode,
  type SourceLabel,
} from './editorModel';

/** The image URL a presented asset value shows, or `null` when the value has no image. */
export function assetUrl(name: string, value: unknown): string | null {
  const asset = presentedAsset(name, value);
  if (asset === null) return null;
  if (asset.kind === 'asset') return typeof asset.url === 'string' ? asset.url : null;
  return bundledImageUrl(name);
}

function joinIds(...ids: (string | undefined | null | false)[]): string | undefined {
  const joined = ids.filter((id): id is string => typeof id === 'string' && id !== '').join(' ');
  return joined === '' ? undefined : joined;
}

export interface FieldRowProps {
  name: string;
  /** The value the field shows: the pending draft, or the value the saved state gives. */
  value: unknown;
  mode: EditorMode;
  source: SourceLabel;
  /** A Locked_Field shows its value read-only (Req 25.4). */
  locked: boolean;
  /** Failure reasons for this field. */
  messages: readonly string[];
  /** Keeps element ids unique on the page. */
  idPrefix: string;
  /** Alt text of an image field. Hero_Art passes an empty string. */
  alt?: string;
  uploading: boolean;
  /** Message of the last failed upload for this image field. */
  uploadMessage?: string;
  /** Called with the new draft. `null` clears the field. */
  onChange: (value: unknown) => void;
  onUpload: (file: File) => void;
}

interface ControlContext {
  id: string;
  labelId: string;
  describedBy?: string;
  invalid: boolean;
}

/** One editor field: its label and source, its control, its hint, its failure reasons and its clear action. */
export default function FieldRow(props: FieldRowProps) {
  const { name, value, mode, source, locked, messages, idPrefix } = props;
  const spec = FIELDS[name];
  const id = `${idPrefix}-${name}`;
  const labelId = `${id}-label`;
  const hintId = `${id}-hint`;
  const messageIds = messages.map((_, index) => `${id}-message-${index}`);
  const hint = FIELD_HINTS[name];
  const ctx: ControlContext = {
    id,
    labelId,
    describedBy: joinIds(hint ? hintId : undefined, ...messageIds),
    invalid: messages.length > 0,
  };
  const composite =
    spec.kind === FIELD_KIND.ASSET || spec.kind === FIELD_KIND.TEXT_LIST || spec.kind === FIELD_KIND.TOPICS;
  const canClear = !locked && (mode === 'user' ? source === 'user' : source === 'org');
  return (
    <div
      role={composite ? 'group' : undefined}
      aria-labelledby={composite ? labelId : undefined}
      className="space-y-2"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span id={labelId} className="field-label">
          {FIELD_LABELS[name] ?? name}
        </span>
        <span className="badge badge-outline">{SOURCE_TEXT[source]}</span>
      </div>
      {locked ? (
        <div className="space-y-1">
          <p className="rounded-xl border border-line bg-chrome p-3 text-sm text-fg">{summaryOf(name, value)}</p>
          <p className="field-hint">Set by your organisation.</p>
        </div>
      ) : (
        <Control
          name={name}
          value={value}
          alt={props.alt}
          ctx={ctx}
          uploading={props.uploading}
          uploadMessage={props.uploadMessage}
          onChange={props.onChange}
          onUpload={props.onUpload}
        />
      )}
      {hint && (
        <p id={hintId} className="field-hint">
          {hint}
        </p>
      )}
      {messages.map((message, index) => (
        <p key={messageIds[index]} id={messageIds[index]} className="field-error">
          {message}
        </p>
      ))}
      {canClear && (
        <button type="button" onClick={() => props.onChange(null)} className="btn-ghost">
          {mode === 'user' ? 'Use inherited value' : 'Use default branding'}
        </button>
      )}
    </div>
  );
}

interface ControlProps {
  name: string;
  value: unknown;
  alt?: string;
  ctx: ControlContext;
  uploading: boolean;
  uploadMessage?: string;
  onChange: (value: unknown) => void;
  onUpload: (file: File) => void;
}

function Control({ name, value, alt, ctx, uploading, uploadMessage, onChange, onUpload }: ControlProps) {
  const spec = FIELDS[name];
  const label = FIELD_LABELS[name] ?? name;
  switch (spec.kind) {
    case FIELD_KIND.TEXT:
      return <TextControl name={name} value={value} ctx={ctx} onChange={onChange} />;
    case FIELD_KIND.BOOL:
      return (
        <input
          id={ctx.id}
          type="checkbox"
          checked={value === true}
          aria-labelledby={ctx.labelId}
          aria-describedby={ctx.describedBy}
          onChange={(event) => onChange(event.target.checked)}
          className="h-5 w-5 accent-accent"
        />
      );
    case FIELD_KIND.COLOUR:
      return (
        <ColourInput
          value={value}
          id={ctx.id}
          labelId={ctx.labelId}
          describedBy={ctx.describedBy}
          invalid={ctx.invalid}
          onChange={onChange}
        />
      );
    case FIELD_KIND.FONT:
      return (
        <select
          id={ctx.id}
          value={typeof value === 'string' ? value : ''}
          aria-labelledby={ctx.labelId}
          aria-describedby={ctx.describedBy}
          onChange={(event) => onChange(event.target.value)}
          className="field-input max-w-md"
        >
          {FONT_FAMILIES.map((font) => (
            <option key={font.family} value={font.family}>
              {font.family}
            </option>
          ))}
        </select>
      );
    case FIELD_KIND.ASSET:
      return (
        <AssetControl
          name={name}
          value={value}
          alt={alt ?? ''}
          ctx={ctx}
          uploading={uploading}
          message={uploadMessage}
          onUpload={onUpload}
        />
      );
    case FIELD_KIND.TEXT_LIST:
      return (
        <TextListControl
          items={Array.isArray(value) ? value : []}
          max={spec.max_items ?? 0}
          itemLabel={label}
          onChange={onChange}
        />
      );
    case FIELD_KIND.TOPICS:
      return (
        <TopicsControl items={Array.isArray(value) ? value : []} max={spec.max_items ?? 0} onChange={onChange} />
      );
    default:
      return null;
  }
}

function TextControl({
  name,
  value,
  ctx,
  onChange,
}: {
  name: string;
  value: unknown;
  ctx: ControlContext;
  onChange: (value: unknown) => void;
}) {
  const text = typeof value === 'string' ? value : '';
  const counterId = `${ctx.id}-count`;
  const count = codePoints(normalise(text));
  return (
    <>
      <input
        id={ctx.id}
        type="text"
        value={text}
        aria-labelledby={ctx.labelId}
        aria-describedby={joinIds(counterId, ctx.describedBy)}
        aria-invalid={ctx.invalid || undefined}
        onChange={(event) => onChange(event.target.value)}
        className="field-input"
      />
      <p id={counterId} className="field-hint">
        {`${count} of ${FIELDS[name]?.max_len ?? 0} characters`}
      </p>
    </>
  );
}

/** A colour as a text value with a native picker. The picker appears only for a valid `#rrggbb` value. */
function ColourInput({
  value,
  id,
  labelId,
  ariaLabel,
  describedBy,
  invalid,
  onChange,
}: {
  value: unknown;
  id: string;
  labelId?: string;
  ariaLabel?: string;
  describedBy?: string;
  invalid: boolean;
  onChange: (value: unknown) => void;
}) {
  const text = typeof value === 'string' ? value : '';
  return (
    <div className="flex flex-wrap items-center gap-2">
      {isColour(text) && (
        <input
          type="color"
          value={text.toLowerCase()}
          aria-label={`${ariaLabel ?? 'Colour'}: colour picker`}
          onChange={(event) => onChange(event.target.value)}
          className="h-10 w-12 cursor-pointer rounded-lg border border-line bg-panel p-1"
        />
      )}
      <input
        id={id}
        type="text"
        value={text}
        aria-labelledby={labelId}
        aria-label={labelId ? undefined : ariaLabel}
        aria-describedby={describedBy}
        aria-invalid={invalid || undefined}
        spellCheck={false}
        onChange={(event) => onChange(event.target.value)}
        className="field-input max-w-[12rem] font-mono"
      />
    </div>
  );
}

function AssetControl({
  name,
  value,
  alt,
  ctx,
  uploading,
  message,
  onUpload,
}: {
  name: string;
  value: unknown;
  alt: string;
  ctx: ControlContext;
  uploading: boolean;
  message?: string;
  onUpload: (file: File) => void;
}) {
  const url = assetUrl(name, value);
  const usesDefault = presentedAsset(name, value)?.kind === 'default';
  const uploadHintId = `${ctx.id}-upload-hint`;
  return (
    <div className="space-y-3">
      {url !== null ? (
        <img src={url} alt={alt} className="h-20 w-auto max-w-full rounded-xl bg-chrome object-contain p-2" />
      ) : (
        <p className="text-sm text-muted">{usesDefault ? 'Using the default branding image.' : 'No image is set.'}</p>
      )}
      <input
        id={ctx.id}
        type="file"
        accept={ASSET_ACCEPT}
        disabled={uploading}
        aria-labelledby={ctx.labelId}
        aria-describedby={joinIds(uploadHintId, ctx.describedBy)}
        aria-invalid={ctx.invalid || message ? true : undefined}
        onChange={(event) => {
          const file = event.currentTarget.files?.[0];
          event.currentTarget.value = '';
          if (file) onUpload(file);
        }}
        className="field-input"
      />
      <p id={uploadHintId} className="field-hint">
        PNG, JPEG or WebP, up to 2 MB. The image is saved as soon as it uploads.
      </p>
      {uploading && <p role="status" className="field-hint">Uploading…</p>}
      {message && (
        <p role="alert" className="field-error">
          {message}
        </p>
      )}
    </div>
  );
}

function ItemButtons({
  label,
  index,
  count,
  onMove,
  onRemove,
}: {
  label: string;
  index: number;
  count: number;
  onMove: (delta: -1 | 1) => void;
  onRemove: () => void;
}) {
  return (
    <div className="flex flex-wrap gap-2">
      <button type="button" className="btn-ghost" aria-label={`Move ${label} up`} disabled={index === 0} onClick={() => onMove(-1)}>
        Up
      </button>
      <button
        type="button"
        className="btn-ghost"
        aria-label={`Move ${label} down`}
        disabled={index >= count - 1}
        onClick={() => onMove(1)}
      >
        Down
      </button>
      <button type="button" className="btn-ghost" aria-label={`Remove ${label}`} onClick={onRemove}>
        Remove
      </button>
    </div>
  );
}

function TextListControl({
  items,
  max,
  itemLabel,
  onChange,
}: {
  items: readonly unknown[];
  max: number;
  itemLabel: string;
  onChange: (value: unknown) => void;
}) {
  const list = items.map((item) => (typeof item === 'string' ? item : ''));
  return (
    <div className="space-y-3">
      <ol className="space-y-2">
        {list.map((item, index) => {
          const label = `${itemLabel} ${index + 1}`;
          return (
            <li key={index} className="flex flex-wrap items-center gap-2">
              <input
                type="text"
                value={item}
                aria-label={label}
                onChange={(event) => onChange(replaceItem(list, index, event.target.value))}
                className="field-input min-w-0 flex-1"
              />
              <ItemButtons
                label={label}
                index={index}
                count={list.length}
                onMove={(delta) => onChange(moveItem(list, index, delta))}
                onRemove={() => onChange(removeItem(list, index))}
              />
            </li>
          );
        })}
      </ol>
      <button
        type="button"
        className="btn-secondary"
        disabled={list.length >= max}
        onClick={() => onChange(addItem(list, '', max))}
      >
        Add item
      </button>
    </div>
  );
}

interface Topic {
  label: string;
  glyph: string;
  tint: string;
}

function topicOf(item: unknown): Topic {
  if (!isRecord(item)) return { label: '', glyph: '', tint: '' };
  return {
    label: typeof item.label === 'string' ? item.label : '',
    glyph: typeof item.glyph === 'string' ? item.glyph : '',
    tint: typeof item.tint === 'string' ? item.tint : '',
  };
}

function TopicsControl({
  items,
  max,
  onChange,
}: {
  items: readonly unknown[];
  max: number;
  onChange: (value: unknown) => void;
}) {
  const topics = items.map(topicOf);
  const lastTint = topics.length > 0 ? (topics[topics.length - 1]?.tint ?? '') : '';
  return (
    <div className="space-y-3">
      <ol className="space-y-3">
        {topics.map((topic, index) => {
          const label = `Topic ${index + 1}`;
          const update = (patch: Partial<Topic>) => onChange(replaceItem(topics, index, { ...topic, ...patch }));
          return (
            <li key={index} className="space-y-2 rounded-2xl border border-line p-3">
              <div className="flex flex-wrap items-center gap-2">
                <input
                  type="text"
                  value={topic.label}
                  aria-label={`${label} label`}
                  onChange={(event) => update({ label: event.target.value })}
                  className="field-input min-w-0 flex-1"
                />
                <select
                  value={topic.glyph}
                  aria-label={`${label} glyph`}
                  onChange={(event) => update({ glyph: event.target.value })}
                  className="field-input w-auto"
                >
                  {ICON_GLYPHS.map((glyph) => (
                    <option key={glyph} value={glyph}>
                      {glyph}
                    </option>
                  ))}
                </select>
              </div>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <ColourInput
                  value={topic.tint}
                  id={`topic-${index}-tint`}
                  ariaLabel={`${label} tint`}
                  invalid={false}
                  onChange={(next) => update({ tint: typeof next === 'string' ? next : '' })}
                />
                <ItemButtons
                  label={label}
                  index={index}
                  count={topics.length}
                  onMove={(delta) => onChange(moveItem(topics, index, delta))}
                  onRemove={() => onChange(removeItem(topics, index))}
                />
              </div>
            </li>
          );
        })}
      </ol>
      <button
        type="button"
        className="btn-secondary"
        disabled={topics.length >= max}
        onClick={() => onChange(addItem(topics, { label: '', glyph: ICON_GLYPHS[0] ?? '', tint: lastTint }, max))}
      >
        Add topic
      </button>
    </div>
  );
}
