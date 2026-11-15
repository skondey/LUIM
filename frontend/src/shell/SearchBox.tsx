import { useEffect, useState, type FormEvent } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import Icon from '../components/layout/Icon';

/** Longest search query the Platform uses, in code points (Req 19.3). */
export const SEARCH_QUERY_MAX = 200;

/** The query to search for: NFC, trimmed, cut to 200 code points, then trimmed again. */
export function searchQueryFrom(raw: string): string {
  return Array.from(raw.normalize('NFC').trim()).slice(0, SEARCH_QUERY_MAX).join('').trim();
}

/**
 * Header search. Enter with a non-blank query opens `/search?q=<query>` (Req 19.1). The results come
 * from the search view. A blank query sends nothing and keeps the current view (Req 19.7).
 */
export default function SearchBox() {
  const navigate = useNavigate();
  const { pathname, search } = useLocation();
  const [value, setValue] = useState(() => (pathname === '/search' ? queryParam(search) : ''));

  // On the search view, the box shows the query in the URL.
  useEffect(() => {
    if (pathname === '/search') setValue(queryParam(search));
  }, [pathname, search]);

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const query = searchQueryFrom(value);
    if (query === '') return;
    setValue(query);
    navigate(`/search?q=${encodeURIComponent(query)}`);
  };

  return (
    <form role="search" onSubmit={submit} className="relative min-w-0 flex-1 max-w-md">
      <Icon name="search" className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted" />
      <input
        type="search"
        aria-label="Search courses"
        placeholder="Search a topic, skill, or course…"
        value={value}
        onChange={(event) => setValue(event.target.value)}
        className="field-input py-2 pl-9"
      />
    </form>
  );
}

function queryParam(search: string): string {
  return new URLSearchParams(search).get('q') ?? '';
}
