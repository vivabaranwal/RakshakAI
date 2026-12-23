import { create } from 'zustand';

const KEY_DOC = 'rakshak_doc_id';
const KEY_MODE = 'rakshak_mode';

// Older versions of the app stored a number here, which no longer works.
const isDocId = (id) => typeof id === 'string' && /^[0-9a-f]{32}$/.test(id);

const readStoredId = () => {
    const raw = localStorage.getItem(KEY_DOC);
    return isDocId(raw) ? raw : null;
};

export const useDocumentStore = create((set) => ({
    docId: readStoredId(),
    mode: localStorage.getItem(KEY_MODE) || 'Personal',
    activeFileUrl: null,
    clauses: [],
    riskScore: null,
    summary: '',
    title: '',
    ocr: null,
    progress: '',
    selectedClause: null,
    isProcessing: false,
    error: '',

    setMode: (mode) => {
        localStorage.setItem(KEY_MODE, mode);
        set({ mode });
    },

    setDocId: (id) => {
        if (!isDocId(id)) return;
        localStorage.setItem(KEY_DOC, id);
        set({ docId: id });
    },

    setActiveFileUrl: (activeFileUrl) => set({ activeFileUrl }),
    setIsProcessing: (isProcessing) => set({ isProcessing }),
    setProgress: (progress) => set({ progress }),
    setError: (error) => set({ error, isProcessing: false }),
    setSelectedClause: (selectedClause) => set({ selectedClause }),

    setDocumentData: ({ url, clauses, riskScore, summary = '', docId = null, title = '', ocr = null }) =>
        set((state) => {
            const finalId = docId ?? state.docId;
            if (isDocId(finalId)) localStorage.setItem(KEY_DOC, finalId);
            return {
                activeFileUrl: url ?? state.activeFileUrl,
                clauses: clauses ?? [],
                riskScore: riskScore ?? null,
                summary,
                title,
                ocr,
                progress: '',
                docId: finalId,
                selectedClause: null,
                isProcessing: false,
                error: '',
            };
        }),

    reset: () => {
        localStorage.removeItem(KEY_DOC);
        set({
            docId: null,
            activeFileUrl: null,
            clauses: [],
            riskScore: null,
            summary: '',
            title: '',
            ocr: null,
            progress: '',
            selectedClause: null,
            isProcessing: false,
            error: '',
        });
    },
}));
