import { useEffect, useState } from 'react';
import { api } from '../lib/api';

const RETRY_MS = 5000;
const GIVE_UP_MS = 90 * 1000;
// A server that is already awake answers before this, so no banner flashes up.
const BANNER_DELAY_MS = 1000;

/**
 * Wakes the free-tier backend and reports how it is doing:
 * 'checking' | 'waking' | 'ready' | 'unreachable'.
 */
export function useServerStatus() {
    const [status, setStatus] = useState('checking');
    const [problems, setProblems] = useState([]);

    useEffect(() => {
        let stopped = false;
        let retryTimer;
        const started = Date.now();
        const bannerTimer = setTimeout(() => setStatus('waking'), BANNER_DELAY_MS);

        const check = async () => {
            const attemptStarted = Date.now();
            try {
                const { data } = await api.get('/health', { timeout: RETRY_MS });
                if (stopped) return;
                clearTimeout(bannerTimer);
                setProblems(data.problems ?? []);
                setStatus('ready');
            } catch {
                if (stopped) return;
                if (Date.now() - started >= GIVE_UP_MS) {
                    setStatus('unreachable');
                    return;
                }
                const wait = Math.max(0, RETRY_MS - (Date.now() - attemptStarted));
                retryTimer = setTimeout(check, wait);
            }
        };
        check();

        return () => {
            stopped = true;
            clearTimeout(bannerTimer);
            clearTimeout(retryTimer);
        };
    }, []);

    return { status, problems };
}
