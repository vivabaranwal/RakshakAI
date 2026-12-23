import { useState, useCallback, useEffect, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import { motion } from 'framer-motion';
import { UploadCloud, AlertTriangle, X, FileText, RotateCcw, ArrowLeft } from 'lucide-react';

import { api, errorMessage, fileUrl, SLOW_REQUEST } from '../lib/api';
import { useDocumentStore } from '../store/useDocumentStore';
import HighlightViewer from '../components/HighlightViewer';
import LegalAssistant from '../components/LegalAssistant';
import RiskFeed from '../components/RiskFeed';
import ServerBanner from '../components/ServerBanner';

const POLL_MS = 2500;
// OCR on the free server takes about 40 seconds a page. The backend gives up on
// a file after 25 minutes, so this only catches a server that went away.
const POLL_TIMEOUT_MS = 30 * 60 * 1000;
const MAX_POLL_FAILURES = 5;

const MAX_UPLOAD_BYTES = 15 * 1024 * 1024;
const ACCEPTED = '.pdf,.png,.jpg,.jpeg,.webp,application/pdf,image/png,image/jpeg,image/webp';
const ACCEPTED_NAME = /\.(pdf|png|jpe?g|webp)$/i;

const SAMPLES = [
    { label: 'Try a sample contract', file: 'sample-rental-agreement.pdf' },
    { label: 'Try a scanned contract', file: 'sample-scanned-agreement.pdf' },
];

const toDocument = (data, url, docId) => ({
    url,
    clauses: data.clauses,
    riskScore: data.risk_score,
    summary: data.analysis_summary,
    title: data.title,
    ocr: data.ocr_pages ? { pages: data.ocr_pages, lowConfidence: data.ocr_low_confidence } : null,
    docId,
});

const MODE_COPY = {
    Personal: {
        heading: 'Personal Shield',
        blurb: 'Upload a rental agreement, offer letter, loan document, or any contract you have been asked to sign. Rakshak AI checks it against Indian law and explains the risks in plain language.',
        accent: 'blue',
    },
    Enterprise: {
        heading: 'Enterprise Engine',
        blurb: 'Review commercial contracts for lopsided indemnity, liability, IP and payment terms — benchmarked against the Indian Contract Act, MSMED Act and DPDP Act.',
        accent: 'emerald',
    },
    Govt: {
        heading: 'Govt Watchdog',
        blurb: 'Audit tenders and procurement documents against GFR 2017, CVC guidelines and the Competition Act, 2002 for irregularities and collusion indicators.',
        accent: 'violet',
    },
};

// All three personas share the latte accent; the mode is named in the header
// rather than colour-coded, so the palette stays coherent.
const LATTE_ACCENT = {
    ring: 'border-latte-accent',
    btn: 'bg-latte-ink border-latte-ink hover:bg-latte-accent hover:border-latte-accent',
    text: 'text-latte-accent',
};
const ACCENT = {
    blue: LATTE_ACCENT,
    emerald: LATTE_ACCENT,
    violet: LATTE_ACCENT,
};

export default function Workspace({ mode }) {
    const navigate = useNavigate();
    const {
        docId, activeFileUrl, clauses, riskScore, summary, title, isProcessing, error,
        setDocumentData, selectedClause, setSelectedClause, reset,
        setActiveFileUrl, setIsProcessing, setDocId, setMode, setError, ocr, progress, setProgress,
    } = useDocumentStore();

    const [uploading, setUploading] = useState(false);
    const [file, setFile] = useState(null);
    const [dragging, setDragging] = useState(false);
    // Which pane is showing below lg, where the split view doesn't fit.
    const [mobileTab, setMobileTab] = useState('risks');
    const cancelled = useRef(false);

    const copy = MODE_COPY[mode] ?? MODE_COPY.Personal;
    const accent = ACCENT[copy.accent];

    useEffect(() => { setMode(mode); }, [mode, setMode]);

    // Cancel any in-flight polling when leaving the page.
    useEffect(() => {
        cancelled.current = false;
        return () => { cancelled.current = true; };
    }, []);

    // Go back to the upload view with the reason. Staying in the split view would
    // show an empty risk list, which reads as "no risks found".
    const fail = useCallback((message) => {
        reset();
        setError(message);
    }, [reset, setError]);

    const poll = useCallback(async (id, url) => {
        const started = Date.now();
        let failures = 0;
        while (!cancelled.current) {
            if (Date.now() - started > POLL_TIMEOUT_MS) {
                fail('Analysis is taking longer than expected. Please try again.');
                return;
            }
            await new Promise((r) => setTimeout(r, POLL_MS));
            if (cancelled.current) return;
            try {
                const { data } = await api.get(`/status/${id}`);
                if (cancelled.current) return;
                failures = 0;
                if (data.status === 'COMPLETED') {
                    // Load the file again: a sideways scan is saved upright.
                    setDocumentData(toDocument(data.data, `${url}?done`, id));
                    return;
                }
                if (data.status === 'FAILED') {
                    fail(data.error || 'Analysis failed.');
                    return;
                }
                setProgress(data.progress || '');
            } catch (err) {
                failures += 1;
                if (err?.response?.status === 404 || failures >= MAX_POLL_FAILURES) {
                    fail(errorMessage(err, 'Lost connection while checking analysis status.'));
                    return;
                }
            }
        }
    }, [setDocumentData, setProgress, fail]);

    // Restore a previous session on refresh.
    useEffect(() => {
        if (!docId || activeFileUrl) return;
        const url = fileUrl(docId);
        setActiveFileUrl(url);
        setIsProcessing(true);

        api.get(`/status/${docId}`)
            .then(({ data }) => {
                if (data.status === 'COMPLETED') {
                    setDocumentData(toDocument(data.data, url, docId));
                } else if (data.status === 'FAILED') {
                    fail(data.error || 'Analysis failed.');
                } else {
                    poll(docId, url);
                }
            })
            .catch((err) => {
                if (err?.response?.status === 404) reset();
                // The server may still be waking up, so keep trying.
                else poll(docId, url);
            });
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    const pickFile = (f) => {
        setError('');
        if (!f) return;
        if (!ACCEPTED_NAME.test(f.name)) {
            setError('Only PDF, PNG, JPG and WEBP files are supported.');
            return;
        }
        if (f.size > MAX_UPLOAD_BYTES) {
            setError('That file is larger than 15 MB.');
            return;
        }
        setFile(f);
    };

    const onDrop = useCallback((e) => {
        e.preventDefault();
        setDragging(false);
        pickFile(e.dataTransfer.files[0]);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    const upload = async (chosen) => {
        setUploading(true);
        setError('');
        setProgress('');
        setIsProcessing(true);

        const form = new FormData();
        form.append('file', chosen);
        form.append('mode', mode);

        try {
            const { data } = await api.post('/analyze', form, SLOW_REQUEST);
            const id = data.doc_id;
            setDocId(id);
            const url = fileUrl(id);
            setActiveFileUrl(url);
            await poll(id, url);
        } catch (err) {
            setError(errorMessage(err, 'Could not start the analysis.'));
        } finally {
            setUploading(false);
        }
    };

    const trySample = async (name) => {
        setError('');
        try {
            const res = await fetch(`/samples/${name}`);
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            await upload(new File([await res.blob()], name, { type: 'application/pdf' }));
        } catch {
            setError('The sample could not be loaded. Please try again.');
        }
    };

    const startOver = () => { reset(); setFile(null); };

    // ---------- Upload view ----------
    if (!activeFileUrl) {
        return (
            <div className="min-h-[100svh] bg-latte-bg dot-grid pt-16">
                <ServerBanner />
                <div className="mx-auto flex w-full max-w-xl flex-col px-5 py-10 animate-fadeIn sm:px-6 sm:py-14">
                    <button
                        onClick={() => navigate('/')}
                        className="mb-6 flex w-fit items-center gap-2 font-sans text-[10px] font-semibold uppercase tracking-[0.2em] text-latte-subtext transition-colors hover:text-latte-ink sm:mb-8"
                    >
                        <ArrowLeft className="h-3 w-3" /> All modes
                    </button>

                    <h1 className="font-serif text-3xl font-medium uppercase tracking-[0.15em] text-latte-ink sm:text-5xl sm:tracking-widest">
                        {copy.heading}
                    </h1>

                    <div className="w-full h-[1.5px] bg-latte-ink my-5 sm:my-6" />

                    <p className="font-serif text-base italic leading-relaxed text-latte-subtext sm:text-lg">{copy.blurb}</p>

                    <div
                        onDrop={onDrop}
                        onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
                        onDragLeave={() => setDragging(false)}
                        onClick={() => !file && document.getElementById('rakshak-file')?.click()}
                        className={`mt-7 flex cursor-pointer flex-col items-center gap-4 rounded-none border-2 border-dashed px-5 py-10 transition-colors duration-200 sm:mt-8 sm:p-14
                            ${dragging || file ? `${accent.ring} bg-latte-surface` : 'border-latte-muted bg-latte-surface hover:border-latte-ink'}`}
                    >
                        <input
                            id="rakshak-file" type="file" accept={ACCEPTED}
                            className="hidden"
                            onChange={(e) => pickFile(e.target.files[0])}
                        />
                        {file ? (
                            <>
                                <FileText className="h-8 w-8 text-latte-ink" strokeWidth={1.5} />
                                <div className="w-full min-w-0 text-center">
                                    <p className="mx-auto max-w-full truncate px-2 font-sans text-sm font-medium text-latte-ink sm:max-w-[280px]">{file.name}</p>
                                    <p className="mt-1 font-sans text-[10px] font-semibold uppercase tracking-[0.2em] text-latte-subtext">
                                        {file.size < 1024 * 1024
                                            ? `${Math.max(1, Math.round(file.size / 1024))} KB`
                                            : `${(file.size / 1024 / 1024).toFixed(2)} MB`}
                                    </p>
                                    <button
                                        onClick={(e) => { e.stopPropagation(); setFile(null); }}
                                        className="mx-auto mt-3 flex items-center gap-1.5 font-sans text-[10px] font-semibold uppercase tracking-[0.2em] text-latte-subtext transition-colors hover:text-red-900"
                                    >
                                        <X className="h-3 w-3" /> Remove
                                    </button>
                                </div>
                            </>
                        ) : (
                            <>
                                <UploadCloud className="h-8 w-8 text-latte-muted" strokeWidth={1.5} />
                                <div className="text-center">
                                    <p className="font-sans text-xs font-semibold uppercase tracking-[0.2em] text-latte-ink">
                                        Drop your contract here
                                    </p>
                                    <p className="mt-2 font-serif text-sm italic text-latte-subtext">PDF, scan or photo (PNG, JPG, WEBP) · max 15 MB, 30 pages</p>
                                </div>
                            </>
                        )}
                    </div>

                    <p className="mt-3 text-center font-sans text-xs text-latte-subtext">
                        Files are deleted automatically after 24 hours.
                    </p>

                    {error && (
                        <motion.div
                            initial={{ opacity: 0, y: -4 }} animate={{ opacity: 1, y: 0 }}
                            className="mt-4 flex items-start gap-2 rounded-none border border-red-800 bg-red-100 p-3 font-sans text-xs text-red-900"
                        >
                            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 flex-none" />
                            <span>{error}</span>
                        </motion.div>
                    )}

                    <button
                        onClick={() => upload(file)}
                        disabled={!file || uploading}
                        className={`mt-8 flex items-center justify-center gap-2.5 rounded-none border-2 px-8 py-3.5
                            font-sans text-xs font-semibold uppercase tracking-[0.2em] text-latte-bg
                            transition-colors duration-200
                            ${accent.btn} disabled:cursor-not-allowed disabled:border-latte-muted
                            disabled:bg-latte-muted disabled:text-latte-subtext`}
                    >
                        {uploading && (
                            <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-latte-bg/30 border-t-latte-bg" />
                        )}
                        {uploading ? 'Uploading…' : 'Analyse document'}
                    </button>

                    <div className="mt-6 border-t border-latte-muted pt-5">
                        <p className="text-center font-serif text-sm italic text-latte-subtext">
                            No contract at hand?
                        </p>
                        <div className="mt-3 flex flex-col gap-3 sm:flex-row">
                            {SAMPLES.map((s) => (
                                <button
                                    key={s.file}
                                    onClick={() => trySample(s.file)}
                                    disabled={uploading}
                                    className="flex-1 rounded-none border-2 border-latte-ink px-4 py-3 font-sans text-[10px] font-semibold uppercase tracking-[0.15em] text-latte-ink transition-colors duration-200 hover:bg-latte-ink hover:text-latte-bg disabled:cursor-not-allowed disabled:opacity-50"
                                >
                                    {s.label}
                                </button>
                            ))}
                        </div>
                    </div>
                </div>
            </div>
        );
    }

    // ---------- Split workspace ----------
    return (
        // min-h-0 on the flex children below is what lets the panes actually
        // size themselves; without it they collapse inside the flex column.
        <div className="flex h-[100svh] flex-col overflow-hidden bg-latte-bg pt-16">
            <div className="flex flex-none flex-wrap items-center justify-between gap-2 border-b-2 border-latte-ink bg-latte-bg px-4 py-2.5 sm:px-6 sm:py-3">
                <span className="font-serif text-base font-medium uppercase tracking-[0.12em] text-latte-ink sm:text-xl sm:tracking-[0.15em]">
                    {copy.heading}
                </span>
                <button
                    onClick={startOver}
                    className="flex items-center gap-2 rounded-none border-2 border-latte-ink bg-transparent px-3 py-2 font-sans text-[10px] font-semibold uppercase tracking-[0.15em] text-latte-ink transition-colors duration-200 hover:bg-latte-ink hover:text-latte-bg sm:px-5 sm:tracking-[0.2em]"
                >
                    <RotateCcw className="h-3 w-3" /> New document
                </button>
            </div>

            {/* On phones the two panes don't fit side by side, so they become
                tabs. From lg up they return to the split view. */}
            <div className="flex flex-none border-b-2 border-latte-ink lg:hidden">
                {[
                    { id: 'risks', label: clauses.length ? `Risks (${clauses.length})` : 'Risks' },
                    { id: 'document', label: 'Document' },
                ].map((t) => (
                    <button
                        key={t.id}
                        onClick={() => setMobileTab(t.id)}
                        className={`flex-1 py-3 font-sans text-[10px] font-semibold uppercase tracking-[0.2em] transition-colors ${
                            mobileTab === t.id
                                ? 'bg-latte-ink text-latte-bg'
                                : 'bg-latte-bg text-latte-subtext'
                        }`}
                    >
                        {t.label}
                    </button>
                ))}
            </div>

            <main className="flex min-h-0 flex-1 flex-col overflow-hidden lg:grid lg:grid-cols-5">
                <div
                    className={`min-h-0 flex-1 overflow-hidden border-latte-ink lg:order-1 lg:col-span-2 lg:flex lg:border-r-2
                        ${mobileTab === 'risks' ? 'flex' : 'hidden'}`}
                >
                    <RiskFeed
                        clauses={clauses}
                        summary={summary}
                        riskScore={riskScore}
                        selected={selectedClause}
                        onSelect={(c) => {
                            setSelectedClause(c);
                            // Jumping to a clause is meaningless if the document
                            // pane is hidden, so switch to it on mobile.
                            if (c && window.innerWidth < 1024) setMobileTab('document');
                        }}
                        isProcessing={isProcessing}
                        title={title}
                        ocr={ocr}
                        progress={progress}
                    />
                </div>
                <div
                    className={`min-h-0 flex-1 overflow-hidden lg:order-2 lg:col-span-3 lg:block
                        ${mobileTab === 'document' ? 'block' : 'hidden'}`}
                >
                    <HighlightViewer />
                </div>
            </main>

            {error && (
                <div className="flex-none border-t-2 border-red-800 bg-red-100 px-5 py-2 font-sans text-xs text-red-900">
                    {error}
                </div>
            )}

            <LegalAssistant />
        </div>
    );
}
