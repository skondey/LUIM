/**
 * Video_Player with an accessible playback-speed control (Req 4.2–4.7).
 *
 * Changing speed only sets `playbackRate` and `preservesPitch`; it never seeks,
 * plays or pauses. The chosen speed is saved per account; a failed save shows a
 * non-blocking status message and keeps the new speed.
 */
import { useCallback, useEffect, useId, useRef, useState, type KeyboardEvent } from 'react';
import { getPlaybackSpeed, savePlaybackSpeed } from '../api/preferences';
import { SPEEDS, initialSpeed as toSpeed, speedLabel, type Speed } from './speed';

export interface VideoPlayerProps {
  src: string;
  captionsSrc?: string;
  captionsLang?: string;
  title: string;
  /** When given, used as the starting speed instead of loading the saved one. */
  initialSpeed?: Speed;
  /** Called when playback reaches the end, after continuous play or after seeking to the end. */
  onEnded?: () => void;
}

export const SAVE_FAILED_MESSAGE = "Couldn't save your playback speed";
const TOAST_MS = 5000;

const focusRing =
  'focus:outline-none focus-visible:ring-2 focus-visible:ring-focus focus-visible:ring-offset-2';

export default function VideoPlayer({
  src,
  captionsSrc,
  captionsLang = 'en',
  title,
  initialSpeed,
  onEnded,
}: VideoPlayerProps) {
  const [speed, setSpeed] = useState<Speed>(toSpeed(initialSpeed));
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(() => SPEEDS.indexOf(toSpeed(initialSpeed)));
  const [announcement, setAnnouncement] = useState('');
  const [toast, setToast] = useState<string | null>(null);

  const videoRef = useRef<HTMLVideoElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const optionRefs = useRef<(HTMLLIElement | null)[]>([]);
  const userChosen = useRef(false);
  const mounted = useRef(true);
  const baseId = useId();
  const listboxId = `${baseId}-speeds`;

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  // Load the saved speed once, unless the caller supplied one. Errors fall back to 1x.
  useEffect(() => {
    if (initialSpeed !== undefined) return;
    let cancelled = false;
    getPlaybackSpeed()
      .catch(() => toSpeed(undefined))
      .then((saved) => {
        if (cancelled || userChosen.current) return;
        setSpeed(saved);
        setActiveIndex(SPEEDS.indexOf(saved));
      });
    return () => {
      cancelled = true;
    };
  }, [initialSpeed]);

  const applyRate = useCallback(() => {
    const video = videoRef.current;
    if (!video) return;
    video.playbackRate = speed;
    video.preservesPitch = true;
  }, [speed]);

  useEffect(applyRate, [applyRate]);

  useEffect(() => {
    if (!toast) return;
    const t = window.setTimeout(() => setToast(null), TOAST_MS);
    return () => window.clearTimeout(t);
  }, [toast]);

  useEffect(() => {
    if (open) optionRefs.current[activeIndex]?.focus();
  }, [open, activeIndex]);

  const openList = () => {
    setActiveIndex(SPEEDS.indexOf(speed));
    setOpen(true);
  };

  const closeList = () => {
    setOpen(false);
    buttonRef.current?.focus();
  };

  const choose = (next: Speed) => {
    userChosen.current = true;
    closeList();
    setActiveIndex(SPEEDS.indexOf(next));
    setSpeed(next);
    setAnnouncement(`Playback speed ${speedLabel(next)}`);
    savePlaybackSpeed(next).then(
      () => {
        if (mounted.current) setToast(null);
      },
      () => {
        if (mounted.current) setToast(SAVE_FAILED_MESSAGE);
      },
    );
  };

  const onButtonKeyDown = (e: KeyboardEvent<HTMLButtonElement>) => {
    if (e.key === 'Enter' || e.key === ' ' || e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      if (open) setOpen(false);
      else openList();
    }
  };

  const onListKeyDown = (e: KeyboardEvent<HTMLUListElement>) => {
    switch (e.key) {
      case 'ArrowDown':
        e.preventDefault();
        setActiveIndex((i) => Math.min(i + 1, SPEEDS.length - 1));
        break;
      case 'ArrowUp':
        e.preventDefault();
        setActiveIndex((i) => Math.max(i - 1, 0));
        break;
      case 'Home':
        e.preventDefault();
        setActiveIndex(0);
        break;
      case 'End':
        e.preventDefault();
        setActiveIndex(SPEEDS.length - 1);
        break;
      case 'Enter':
      case ' ':
        e.preventDefault();
        choose(SPEEDS[activeIndex]);
        break;
      case 'Escape':
        e.preventDefault();
        closeList();
        break;
      case 'Tab':
        setOpen(false);
        break;
      default:
        break;
    }
  };

  return (
    <div className="flex flex-col gap-2">
      <video
        ref={videoRef}
        src={src}
        controls
        aria-label={title}
        title={title}
        onLoadedMetadata={applyRate}
        onEnded={onEnded}
        className="w-full rounded-lg bg-black"
      >
        {captionsSrc && (
          <track kind="captions" src={captionsSrc} srcLang={captionsLang} label="Captions" default />
        )}
      </video>

      <div className="relative inline-block self-start">
        <button
          ref={buttonRef}
          type="button"
          aria-haspopup="listbox"
          aria-expanded={open}
          aria-controls={open ? listboxId : undefined}
          aria-label="Playback speed"
          onClick={() => (open ? setOpen(false) : openList())}
          onKeyDown={onButtonKeyDown}
          onKeyUp={(e) => {
            if (e.key === ' ') e.preventDefault();
          }}
          className={`rounded-md border border-field-border px-3 py-1.5 text-sm font-medium text-fg hover:bg-hover ${focusRing}`}
        >
          Speed {speedLabel(speed)}
        </button>

        {open && (
          <ul
            id={listboxId}
            role="listbox"
            aria-label="Playback speed"
            aria-activedescendant={`${baseId}-opt-${activeIndex}`}
            onKeyDown={onListKeyDown}
            className="absolute left-0 z-10 mt-1 min-w-full rounded-md border border-line bg-panel py-1 shadow-lg"
          >
            {SPEEDS.map((s, i) => (
              <li
                key={s}
                id={`${baseId}-opt-${i}`}
                ref={(el) => {
                  optionRefs.current[i] = el;
                }}
                role="option"
                aria-selected={s === speed}
                tabIndex={i === activeIndex ? 0 : -1}
                onClick={() => choose(s)}
                onMouseEnter={() => setActiveIndex(i)}
                className={`cursor-pointer px-3 py-1.5 text-sm ${
                  s === speed ? 'font-semibold text-fg' : 'text-fg/80'
                } ${i === activeIndex ? 'bg-hover' : ''} ${focusRing}`}
              >
                {speedLabel(s)}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div aria-live="polite" className="sr-only" data-testid="speed-announcer">
        {announcement}
      </div>

      {toast && (
        <div
          role="status"
          className="fixed bottom-4 right-4 z-50 rounded-md bg-chrome px-4 py-2 text-sm text-fg shadow-lg"
        >
          {toast}
        </div>
      )}
    </div>
  );
}
