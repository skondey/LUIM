import { Link } from 'react-router-dom';

export default function NotFoundPage() {
  return (
    <div className="space-y-4">
      <h1 className="text-3xl">Page not found</h1>
      <Link to="/enroll/upload" className="font-semibold text-brand-navy underline">
        Go to voice enrollment
      </Link>
    </div>
  );
}
