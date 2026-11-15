/**
 * The tabs of a lesson (Req 14.1, 14.6). Lesson is always shown. Demo, Lab and Check knowledge
 * are shown only when the lesson or its season has that content.
 */
import type { LessonContent } from '../shared/courseModel';

export type TabId = 'lesson' | 'demo' | 'lab' | 'check';

export interface TabItem {
  id: TabId;
  label: string;
}

export function visibleTabs(content: LessonContent): TabItem[] {
  const tabs: TabItem[] = [{ id: 'lesson', label: 'Lesson' }];
  if (content.demo) tabs.push({ id: 'demo', label: 'Demo' });
  if (content.lab) tabs.push({ id: 'lab', label: 'Lab' });
  if (content.quiz) tabs.push({ id: 'check', label: 'Check knowledge' });
  return tabs;
}

/**
 * The next-lesson link appears once the lesson is completed and every shown Lab or Check knowledge
 * item is done (Req 14.10). A lesson with a lab keeps the link hidden, because the local lab view
 * has no validator results to report a pass with. Until a hosted sandbox reports passes, that
 * lesson gets no next link.
 */
export function nextLinkReady(content: LessonContent, completed: boolean, quizSubmitted: boolean): boolean {
  if (!completed) return false;
  if (content.lab) return false;
  return !content.quiz || quizSubmitted;
}
