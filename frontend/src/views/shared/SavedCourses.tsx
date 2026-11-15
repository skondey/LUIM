import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from 'react';
import { saveCourse, unsaveCourse } from '../../learning/api';
import { useToast } from '../../shell/ToastProvider';

/**
 * Saved_List state for one view. Every save toggle for a course in the view reads the same value,
 * so a change made in one place shows in the others (Req 12.7). A toggle that the server rejects
 * leaves the saved state unchanged and shows a Toast (Req 12.12).
 */
interface SavedValue {
  /** The saved state of `slug`: the last change made in this view, or `serverSaved` when none. */
  isSaved: (slug: string, serverSaved: boolean) => boolean;
  /** True while a change for `slug` is in flight. */
  isPending: (slug: string) => boolean;
  /** Adds or removes `slug`, given its current saved state. */
  toggle: (slug: string, currentlySaved: boolean) => Promise<void>;
}

const SavedContext = createContext<SavedValue | null>(null);

export function SavedCoursesProvider({ children }: { children: ReactNode }) {
  const { show } = useToast();
  const [overrides, setOverrides] = useState<Record<string, boolean>>({});
  const [pending, setPending] = useState<Record<string, boolean>>({});
  const inFlight = useRef(new Set<string>());

  const toggle = useCallback(
    async (slug: string, currentlySaved: boolean): Promise<void> => {
      if (inFlight.current.has(slug)) return;
      inFlight.current.add(slug);
      setPending((prev) => ({ ...prev, [slug]: true }));
      try {
        const result = currentlySaved ? await unsaveCourse(slug) : await saveCourse(slug);
        setOverrides((prev) => ({ ...prev, [slug]: result.saved }));
        show(result.saved ? 'Course saved to your collection.' : 'Course removed from saved.');
      } catch {
        show('The change was not saved. Try again.');
      } finally {
        inFlight.current.delete(slug);
        setPending((prev) => ({ ...prev, [slug]: false }));
      }
    },
    [show],
  );

  const value = useMemo<SavedValue>(
    () => ({
      isSaved: (slug, serverSaved) => (Object.prototype.hasOwnProperty.call(overrides, slug) ? overrides[slug] : serverSaved),
      isPending: (slug) => pending[slug] === true,
      toggle,
    }),
    [overrides, pending, toggle],
  );

  return <SavedContext.Provider value={value}>{children}</SavedContext.Provider>;
}

export function useSavedCourses(): SavedValue {
  const value = useContext(SavedContext);
  if (value === null) throw new Error('useSavedCourses must be used inside SavedCoursesProvider');
  return value;
}
