import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getPlaybackSpeed, savePlaybackSpeed } from '../api/preferences';
import VideoPlayer, { SAVE_FAILED_MESSAGE } from './VideoPlayer';

vi.mock('../api/preferences', () => ({
  getPlaybackSpeed: vi.fn(),
  savePlaybackSpeed: vi.fn(),
}));

const getMock = vi.mocked(getPlaybackSpeed);
const saveMock = vi.mocked(savePlaybackSpeed);

const flush = () => act(async () => {});

async function mount(props: Partial<Parameters<typeof VideoPlayer>[0]> = {}) {
  const utils = render(<VideoPlayer src="/v/s01e01.mp4" title="Episode 1" {...props} />);
  await flush();
  const video = utils.container.querySelector('video') as HTMLVideoElement;
  return { ...utils, video };
}

const speedButton = () => screen.getByRole('button', { name: 'Playback speed' });

beforeEach(() => {
  getMock.mockResolvedValue(1);
  saveMock.mockImplementation(async (s) => s);
});

afterEach(() => {
  vi.clearAllMocks();
});

describe('VideoPlayer', () => {
  it('renders native controls with a default captions track', async () => {
    const { video } = await mount({ captionsSrc: '/v/s01e01.vtt', captionsLang: 'en' });
    expect(video).toHaveAttribute('controls');
    const track = video.querySelector('track');
    expect(track).toHaveAttribute('kind', 'captions');
    expect(track).toHaveAttribute('src', '/v/s01e01.vtt');
    expect(track).toHaveAttribute('default');
  });

  it('exposes the speed control name and current value', async () => {
    await mount();
    const button = speedButton();
    expect(button).toHaveAttribute('aria-haspopup', 'listbox');
    expect(button).toHaveAttribute('aria-expanded', 'false');
    expect(button).toHaveTextContent('Speed 1×');
  });

  it('starts at the saved speed and falls back to 1× when loading fails', async () => {
    getMock.mockResolvedValueOnce(1.25);
    const { video, unmount } = await mount();
    expect(speedButton()).toHaveTextContent('Speed 1.25×');
    expect(video.playbackRate).toBe(1.25);
    unmount();

    getMock.mockRejectedValueOnce(new Error('offline'));
    await mount();
    expect(speedButton()).toHaveTextContent('Speed 1×');
  });

  it('opens with Enter, moves with arrows, selects with Enter and announces the change', async () => {
    const { video } = await mount();
    const button = speedButton();
    button.focus();

    fireEvent.keyDown(button, { key: 'Enter' });
    expect(button).toHaveAttribute('aria-expanded', 'true');
    const options = screen.getAllByRole('option');
    expect(options.map((o) => o.textContent)).toEqual(['0.75×', '1×', '1.25×']);
    expect(options[1]).toHaveAttribute('aria-selected', 'true');
    expect(options[1]).toHaveFocus();

    fireEvent.keyDown(document.activeElement as Element, { key: 'ArrowDown' });
    expect(options[2]).toHaveFocus();
    fireEvent.keyDown(document.activeElement as Element, { key: 'Enter' });
    await flush();

    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
    expect(button).toHaveFocus();
    expect(button).toHaveTextContent('Speed 1.25×');
    expect(video.playbackRate).toBe(1.25);
    expect(video.preservesPitch).toBe(true);
    expect(screen.getByTestId('speed-announcer')).toHaveAttribute('aria-live', 'polite');
    expect(screen.getByTestId('speed-announcer')).toHaveTextContent('Playback speed 1.25×');
    expect(saveMock).toHaveBeenCalledWith(1.25);
  });

  it('opens with Space and Escape closes without changing speed, returning focus', async () => {
    await mount();
    const button = speedButton();
    button.focus();

    fireEvent.keyDown(button, { key: ' ' });
    expect(screen.getByRole('listbox')).toBeInTheDocument();
    fireEvent.keyDown(document.activeElement as Element, { key: 'ArrowUp' });
    expect(screen.getAllByRole('option')[0]).toHaveFocus();
    fireEvent.keyDown(document.activeElement as Element, { key: 'Escape' });

    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
    expect(button).toHaveAttribute('aria-expanded', 'false');
    expect(button).toHaveFocus();
    expect(button).toHaveTextContent('Speed 1×');
    expect(saveMock).not.toHaveBeenCalled();
  });

  it('keeps the position and play state when the speed changes', async () => {
    const { video } = await mount();
    let time = 42.5;
    const seeks: number[] = [];
    Object.defineProperty(video, 'currentTime', {
      configurable: true,
      get: () => time,
      set: (v: number) => {
        seeks.push(v);
        time = v;
      },
    });
    Object.defineProperty(video, 'paused', { configurable: true, get: () => false });
    const play = vi.fn();
    const pause = vi.fn();
    video.play = play;
    video.pause = pause;

    fireEvent.click(speedButton());
    fireEvent.click(screen.getByRole('option', { name: '0.75×' }));
    await flush();

    expect(video.playbackRate).toBe(0.75);
    expect(video.currentTime).toBe(42.5);
    expect(seeks).toEqual([]);
    expect(video.paused).toBe(false);
    expect(play).not.toHaveBeenCalled();
    expect(pause).not.toHaveBeenCalled();
  });

  it('shows a non-blocking message when saving fails and keeps the new speed', async () => {
    saveMock.mockRejectedValueOnce(new Error('503'));
    const { video } = await mount();

    fireEvent.click(speedButton());
    fireEvent.click(screen.getByRole('option', { name: '1.25×' }));

    expect(await screen.findByRole('status')).toHaveTextContent(SAVE_FAILED_MESSAGE);
    expect(speedButton()).toHaveTextContent('Speed 1.25×');
    expect(video.playbackRate).toBe(1.25);
    expect(speedButton()).not.toBeDisabled();
  });
});
