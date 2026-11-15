import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import EnvironmentBadge from './EnvironmentBadge';

describe('EnvironmentBadge', () => {
  it('renders nothing when the environment is null, which the server sends for production', () => {
    const { container } = render(<EnvironmentBadge environment={null} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing for the exact name production', () => {
    const { container } = render(<EnvironmentBadge environment="production" />);
    expect(container).toBeEmptyDOMElement();
  });

  it('shows a non-production environment name as plain text, exactly as given', () => {
    render(<EnvironmentBadge environment="staging" />);
    const badge = screen.getByText('staging');
    expect(badge.textContent).toBe('staging');
  });

  it('shows the name exactly, including case and spacing, when it is not the production name', () => {
    render(<EnvironmentBadge environment="Production " />);
    expect(screen.getByText('Production')).toBeInTheDocument();
    expect(screen.getByText('Production').textContent).toBe('Production ');
  });

  it('is shown only from the laptop breakpoint up', () => {
    render(<EnvironmentBadge environment="staging" />);
    expect(screen.getByText('staging')).toHaveClass('hidden', 'laptop:inline-flex');
  });
});
