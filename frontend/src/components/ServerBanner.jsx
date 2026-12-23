import { useServerStatus } from '../hooks/useServerStatus';
import { UNREACHABLE_MESSAGE } from '../lib/api';

export default function ServerBanner() {
    const { status, problems } = useServerStatus();

    let text = '';
    if (status === 'waking') {
        text = 'Waking up the server, this can take up to a minute on the free tier.';
    } else if (status === 'unreachable') {
        text = UNREACHABLE_MESSAGE;
    } else if (status === 'ready' && problems.length) {
        text = `Server setup is incomplete: ${problems.join(' ')}`;
    }
    if (!text) return null;

    const isError = status === 'unreachable';
    return (
        <div
            role="status"
            className={`fixed inset-x-0 top-16 z-40 flex items-center justify-center gap-2.5 border-b px-5 py-2.5 text-center font-sans text-xs
                ${isError ? 'border-red-800 bg-red-100 text-red-900' : 'border-amber-800 bg-amber-100 text-amber-900'}`}
        >
            {status === 'waking' && (
                <span className="h-3 w-3 flex-none animate-spin rounded-full border-2 border-amber-900/30 border-t-amber-900" />
            )}
            {text}
        </div>
    );
}
