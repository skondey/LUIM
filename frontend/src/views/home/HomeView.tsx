import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useBranding } from '../../branding/brandingContext';
import { getLearningStats, getMyLearning, type GoalsResponse } from '../../learning/api';
import { textValue } from '../../shell/identity';
import { useShell } from '../../shell/shellContext';
import IdeaCards from '../shared/IdeaCards';
import { SavedCoursesProvider } from '../shared/SavedCourses';
import { CREATE_PATH, EXPLORE_PATH } from '../shared/paths';
import { topicsOf } from '../shared/topics';
import { useAsync } from '../shared/useAsync';
import AssistantCard from './AssistantCard';
import EditGoalModal from './EditGoalModal';
import HeroPanel from './HeroPanel';
import LearningPathPanel from './LearningPathPanel';
import PickUpPanel from './PickUpPanel';
import PromptPanel from './PromptPanel';
import QuoteCard from './QuoteCard';
import { MilestonePanel, StatsPanel } from './StatsPanels';
import { greetingText } from './goals';

/**
 * The Home view at `/` (Req 9). Each panel loads on its own: the courses, the stats and the
 * learning path fail separately, and each shows its own error with a retry (Req 9.12, 10.12).
 */
export default function HomeView() {
  const navigate = useNavigate();
  const { displayName } = useShell();
  const { values } = useBranding();
  const greeting = textValue(values, 'greeting');
  const topics = topicsOf(values).slice(0, 4);
  const [editing, setEditing] = useState(false);
  const stats = useAsync('home-stats', () => getLearningStats());
  const courses = useAsync('home-courses', async () => (await getMyLearning()).courses);

  // An Inspiration_Topic opens the Create view with the topic as the goal (Req 9.10).
  const createFromTopic = (label: string) => navigate(CREATE_PATH, { state: { goal: label } });

  // The saved goals replace the stats in place, so the panel shows them without a reload (Req 10.5, 10.7).
  const applyGoals = (saved: GoalsResponse) => {
    stats.update((value) => ({
      ...value,
      week: {
        ...value.week,
        goal: saved.weekly_goal,
        milestone_text: saved.milestone_text,
        milestone_source: 'user',
      },
    }));
  };

  return (
    <SavedCoursesProvider>
      <div className="space-y-6">
        <header className="flex flex-wrap items-end justify-between gap-3">
          {greeting !== '' && (
            <h1 className="font-heading text-3xl font-semibold text-fg">
              {greetingText(greeting, displayName)}
              <span aria-hidden="true" className="ml-2 text-accent">
                ✦
              </span>
            </h1>
          )}
          <p className="eyebrow">Your learning journey</p>
        </header>

        <div className="grid gap-6 desktop:grid-cols-[minmax(0,1fr)_17.5rem]">
          <div className="min-w-0 space-y-6">
            <HeroPanel />
            <PromptPanel />
            <section aria-labelledby="home-inspiration" className="space-y-4">
              <h2 id="home-inspiration" className="font-heading text-xl font-semibold text-fg">
                A little inspiration
              </h2>
              {topics.length > 0 && <IdeaCards topics={topics} onSelect={createFromTopic} />}
              <Link to={EXPLORE_PATH} className="inline-block text-sm font-semibold text-fg underline-offset-4 hover:underline">
                Explore all ↗
              </Link>
            </section>
            <PickUpPanel courses={courses} />
          </div>

          <aside aria-label="Learning overview" className="min-w-0 space-y-6">
            <StatsPanel stats={stats} />
            <MilestonePanel stats={stats} onEdit={() => setEditing(true)} />
            <AssistantCard />
            <QuoteCard />
            <LearningPathPanel courses={courses} />
          </aside>
        </div>

        {stats.status === 'ready' && (
          <EditGoalModal
            open={editing}
            weeklyGoal={stats.value.week.goal}
            milestone={stats.value.week.milestone_text}
            onClose={() => setEditing(false)}
            onSaved={(saved) => {
              applyGoals(saved);
              setEditing(false);
            }}
          />
        )}
      </div>
    </SavedCoursesProvider>
  );
}
