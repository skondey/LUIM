import { useEffect, useId } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { searchCourses, type SearchCoursesResponse } from '../../learning/api';
import { CatalogueCard } from '../../pages/billing/CataloguePage';
import { searchQueryFrom } from '../../shell/SearchBox';
import BuyCourseLink from '../shared/BuyCourseLink';
import CourseCard from '../shared/CourseCard';
import ErrorPanel from '../shared/ErrorPanel';
import { SavedCoursesProvider } from '../shared/SavedCourses';
import { CREATE_PATH } from '../shared/paths';
import { useAsync } from '../shared/useAsync';

/**
 * The search view at `/search?q=<query>` (Req 19). The query is trimmed, NFC-normalised and cut to 200
 * code points. Every result is plain text. My learning matches come first, then Catalogue matches.
 */
export default function SearchView() {
  const [params, setParams] = useSearchParams();
  const raw = params.get('q') ?? '';
  const query = searchQueryFrom(raw);
  const baseId = useId();

  // The URL shows the query that was searched, so a long or padded query is replaced in place (Req 19.1, 19.3).
  useEffect(() => {
    if (query !== '' && raw !== query) setParams({ q: query }, { replace: true });
  }, [raw, query, setParams]);

  return (
    <section aria-labelledby={`${baseId}-heading`} className="space-y-6">
      <header className="space-y-2">
        <p className="eyebrow">Search</p>
        <h1 id={`${baseId}-heading`} className="break-words font-heading text-3xl font-semibold text-fg">
          {query === '' ? 'Search your courses' : `Results for \u201C${query}\u201D`}
        </h1>
      </header>

      {query === '' ? (
        <p className="text-muted">Type a topic, skill or course name in the search box.</p>
      ) : (
        <SearchResults key={query} query={query} />
      )}
    </section>
  );
}

function SearchResults({ query }: { query: string }) {
  const navigate = useNavigate();
  const results = useAsync(`search:${query}`, () => searchCourses(query));

  if (results.status === 'loading') {
    return (
      <p role="status" className="text-muted">
        Searching…
      </p>
    );
  }
  if (results.status === 'error') {
    return <ErrorPanel message="The search could not be completed." onRetry={results.retry} />;
  }
  const { mine, catalogue } = results.value;
  if (mine.length === 0 && catalogue.length === 0) {
    return (
      <div className="card space-y-4">
        <p className="font-heading text-lg text-fg">No matching courses yet.</p>
        <button type="button" onClick={() => navigate(CREATE_PATH, { state: { goal: query } })} className="btn-accent">
          Create a course about this
        </button>
      </div>
    );
  }
  return <ResultGroups results={results.value} />;
}

function ResultGroups({ results }: { results: SearchCoursesResponse }) {
  const baseId = useId();
  return (
    <SavedCoursesProvider>
      {results.mine.length > 0 && (
        <section aria-labelledby={`${baseId}-mine`} className="space-y-4">
          <h2 id={`${baseId}-mine`} className="font-heading text-xl font-semibold text-fg">
            In your learning
          </h2>
          <ul className="space-y-4">
            {results.mine.map((course) => (
              <li key={course.slug}>
                <CourseCard course={course} />
              </li>
            ))}
          </ul>
        </section>
      )}
      {results.catalogue.length > 0 && (
        <section aria-labelledby={`${baseId}-catalogue`} className="space-y-4">
          <h2 id={`${baseId}-catalogue`} className="font-heading text-xl font-semibold text-fg">
            From the catalogue
          </h2>
          <ul className="grid gap-4 tablet:grid-cols-2">
            {results.catalogue.map((course) => (
              <li key={course.slug}>
                <CatalogueCard course={course} action={<BuyCourseLink planId={course.plan_id} />} />
              </li>
            ))}
          </ul>
        </section>
      )}
    </SavedCoursesProvider>
  );
}
