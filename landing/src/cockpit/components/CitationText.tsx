import { Fragment } from 'react';

const RECEIPT_RE = /(\[E-[a-f0-9]{12}\])/g;

export function CitationText({
  text,
  onInspectReceipt,
}: {
  text: string;
  onInspectReceipt?: (receiptId: string) => void;
}) {
  const parts = text.split(RECEIPT_RE);
  return (
    <>
      {parts.map((part, idx) => {
        if (/^\[E-[a-f0-9]{12}\]$/.test(part)) {
          const rid = part.slice(1, -1);
          return (
            <button
              key={`${rid}-${idx}`}
              type="button"
              onClick={() => onInspectReceipt?.(rid)}
              className="mx-0.5 inline-flex items-center rounded border border-sky-400/25 bg-sky-400/10 px-1.5 py-0.5 font-mono text-[10.5px] font-medium text-sky-300 transition-colors hover:border-sky-400/50 hover:bg-sky-400/20"
              title={`Inspect cryptographic EvidenceReceipt ${rid}`}
            >
              {rid}
            </button>
          );
        }
        return <Fragment key={idx}>{part}</Fragment>;
      })}
    </>
  );
}
