import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import { BrandingContext, contextFrom } from '../../branding/brandingContext';
import { testDefaultSnapshot } from '../../test/defaultFixture';
import CreateView from './CreateView';

// Topics come from the checked Default_Branding fixture, so this file holds no colour literal.
const defaults = testDefaultSnapshot();
if (defaults === null) throw new Error('The test Default_Branding fixture is not valid.');

const actions = { refresh: async () => undefined, applyEffective: () => false };

function renderCreate(state?: unknown) {
  return render(
    <BrandingContext.Provider value={contextFrom(defaults, 'ready', actions)}>
      <AuthProvider>
        <MemoryRouter initialEntries={[{ pathname: '/courses/new', state }]}>
          <Routes>
            <Route path="/courses/new" element={<CreateView />} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>
    </BrandingContext.Provider>,
  );
}

const optionLabels = (select: HTMLElement) => within(select).getAllByRole('option').map((option) => option.textContent);

describe('CreateView', () => {
  beforeEach(() => {
    // The auth session and the voice list load in the background; a pending request keeps them quiet.
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(() => undefined)));
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('shows the three steps with the first current, and the level, length and style options', () => {
    renderCreate();
    const steps = screen.getByRole('list', { name: 'Steps' });
    const items = within(steps).getAllByRole('listitem');
    expect(items.map((item) => item.textContent)).toEqual(['01 Your idea', '02 Your course', '03 Learn by doing']);
    expect(items[0]).toHaveAttribute('aria-current', 'step');
    expect(items[1]).not.toHaveAttribute('aria-current');

    expect(optionLabels(screen.getByLabelText('Learning level'))).toEqual(['Beginner', 'Intermediate', 'Advanced']);
    expect(screen.getByLabelText('Learning level')).toHaveValue('Beginner');
    expect(screen.getByLabelText('Learning style')).toHaveValue('demo_heavy');
  });

  it('offers the course lengths: left to the Program_Builder, then 2, 5, 10 and 20 hours', () => {
    renderCreate();
    const length = screen.getByLabelText('Course length');
    expect(optionLabels(length)).toEqual([
      'Let the Program_Builder decide',
      '2 hours',
      '5 hours',
      '10 hours',
      '20 hours',
    ]);
    expect(length).toHaveValue('');
  });

  it('rejects an empty goal with the Program_Builder message, keeps the values and does not open the builder', () => {
    renderCreate();
    fireEvent.change(screen.getByLabelText('Learning level'), { target: { value: 'Advanced' } });
    fireEvent.click(screen.getByRole('button', { name: /Build my learning path/ }));

    expect(screen.getByRole('alert')).toHaveTextContent('Enter a program name.');
    expect(screen.getByLabelText('Your learning goal')).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByLabelText('Learning level')).toHaveValue('Advanced');
    expect(screen.getByLabelText('Your learning goal')).toHaveValue('');
    expect(screen.getByRole('heading', { level: 1, name: 'Start with curiosity' })).toBeInTheDocument();
  });

  it('rejects a goal over 200 characters with the Program_Builder message', () => {
    renderCreate();
    fireEvent.change(screen.getByLabelText('Your learning goal'), { target: { value: 'a'.repeat(201) } });
    fireEvent.click(screen.getByRole('button', { name: /Build my learning path/ }));
    expect(screen.getByRole('alert')).toHaveTextContent('Keep the program name under 200 characters.');
  });

  it('opens the Program_Builder with the trimmed goal and the chosen options', async () => {
    renderCreate();
    fireEvent.change(screen.getByLabelText('Your learning goal'), { target: { value: '  Learn Rust  ' } });
    fireEvent.change(screen.getByLabelText('Course length'), { target: { value: '10' } });
    fireEvent.click(screen.getByRole('button', { name: /Build my learning path/ }));

    expect(await screen.findByDisplayValue('Learn Rust')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Start with curiosity' })).not.toBeInTheDocument();
  });

  it('replaces only the goal text when an idea is chosen', () => {
    renderCreate();
    fireEvent.change(screen.getByLabelText('Course length'), { target: { value: '5' } });
    const ideas = screen.getByRole('heading', { name: 'Not sure where to start?' }).parentElement as HTMLElement;
    fireEvent.click(within(ideas).getByRole('button', { name: /Cybersecurity/ }));

    expect(screen.getByLabelText('Your learning goal')).toHaveValue('Cybersecurity');
    expect(screen.getByLabelText('Course length')).toHaveValue('5');
  });

  it('starts with the goal passed in the router state', () => {
    renderCreate({ goal: 'Cloud engineering' });
    expect(screen.getByLabelText('Your learning goal')).toHaveValue('Cloud engineering');
  });
});
