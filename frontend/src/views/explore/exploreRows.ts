/**
 * The rows of the Explore view: every published Catalogue course, in the order the server lists them
 * (Req 16.2). A course on the user's My learning list is an entitled course and shows its progress.
 * Any other course shows the purchase prompt.
 */
import type { LearningCourseItem } from '../../learning/api';
import type { CatalogueCourse } from '../../pages/billing/billingApi';

export type ExploreRow =
  | { kind: 'owned'; course: LearningCourseItem }
  | { kind: 'offer'; course: CatalogueCourse };

/** Merges the Catalogue list with the caller's My learning list by course slug. My learning courses that are not in the Catalogue (Custom_Courses) are left out. */
export function exploreRows(catalogue: readonly CatalogueCourse[], mine: readonly LearningCourseItem[]): ExploreRow[] {
  const held = new Map(mine.map((course) => [course.slug, course] as const));
  return catalogue.map((course): ExploreRow => {
    const owned = held.get(course.slug);
    return owned ? { kind: 'owned', course: owned } : { kind: 'offer', course };
  });
}
