"use client";

import { useCallback, useEffect, useState } from "react";
import { motion, AnimatePresence } from "framer-motion";
import {
  AlertCircle,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Clock,
  ExternalLink,
  Filter,
  Loader2,
  RefreshCw,
  Table2,
  XCircle,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { api, ApiError } from "@/lib/api";
import type { IngestionRecord } from "@/lib/types";

// ── Constants ─────────────────────────────────────────────────────────────────

const PAGE_SIZE = 20;

type StatusFilter = "all" | "completed" | "failed" | "processing" | "pending";

const STATUS_META: Record<string, {
  icon: React.ElementType;
  label: string;
  color: string;
  bg: string;
}> = {
  completed:  { icon: CheckCircle2, label: "Done",       color: "text-emerald-400", bg: "bg-emerald-500/10 border-emerald-500/20" },
  failed:     { icon: XCircle,      label: "Failed",     color: "text-red-400",     bg: "bg-red-500/10 border-red-500/20" },
  processing: { icon: Loader2,      label: "Processing", color: "text-indigo-400",  bg: "bg-indigo-500/10 border-indigo-500/20" },
  pending:    { icon: Clock,        label: "Pending",    color: "text-zinc-500",    bg: "bg-zinc-500/10 border-zinc-500/20" },
};

// ── Status badge ──────────────────────────────────────────────────────────────

function StatusBadge({ status }: { status: string }) {
  const meta = STATUS_META[status] ?? STATUS_META.pending;
  const Icon = meta.icon;
  return (
    <span className={cn(
      "inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-xs font-medium border",
      meta.bg, meta.color
    )}>
      <Icon className={cn("w-2.5 h-2.5", status === "processing" && "animate-spin")} />
      {meta.label}
    </span>
  );
}

// ── Table row ──────────────────────────────────────────────────────────────────

function TableRow({ record, index }: { record: IngestionRecord; index: number }) {
  const date = new Date(record.created_at);
  const dateStr = date.toLocaleDateString("en-GB", {
    day:   "2-digit",
    month: "short",
    year:  "numeric",
  });

  return (
    <motion.tr
      initial={{ opacity: 0, y: 4 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ delay: index * 0.02 }}
      className="group border-b border-zinc-800/60 hover:bg-zinc-900/40 transition-colors"
    >
      {/* ID */}
      <td className="px-4 py-3 text-xs text-zinc-600 tabular-nums font-mono w-12">
        {record.id}
      </td>

      {/* Hash */}
      <td className="px-4 py-3 w-28">
        <span className="font-mono text-xs text-zinc-500 bg-zinc-900 px-1.5 py-0.5 rounded">
          {record.document_hash}
        </span>
      </td>

      {/* Law name */}
      <td className="px-4 py-3 max-w-xs">
        <p className="text-sm text-zinc-300 truncate" title={record.law_name ?? ""}>
          {record.law_name ?? <span className="text-zinc-600 italic">Unknown</span>}
        </p>
      </td>

      {/* Status */}
      <td className="px-4 py-3 w-28">
        <StatusBadge status={record.status} />
      </td>

      {/* Date */}
      <td className="px-4 py-3 w-32 text-xs text-zinc-600 tabular-nums">
        {dateStr}
      </td>

      {/* URL link */}
      <td className="px-4 py-3 w-10">
        {record.source_url && (
          <a
            href={record.source_url}
            target="_blank"
            rel="noopener noreferrer"
            className="text-zinc-700 hover:text-indigo-400 transition-colors opacity-0 group-hover:opacity-100"
            aria-label="Open source URL"
          >
            <ExternalLink className="w-3.5 h-3.5" />
          </a>
        )}
      </td>
    </motion.tr>
  );
}

// ── Main component ─────────────────────────────────────────────────────────────

export function IngestionTable() {
  const [records,    setRecords]    = useState<IngestionRecord[]>([]);
  const [loading,    setLoading]    = useState(false);
  const [error,      setError]      = useState<string | null>(null);
  const [filter,     setFilter]     = useState<StatusFilter>("all");
  const [page,       setPage]       = useState(0);
  const [totalFetched, setTotalFetched] = useState(0);

  const fetchRecords = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await api.getIngestionRecords(200);
      setRecords(data);
      setTotalFetched(data.length);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to fetch records");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { fetchRecords(); }, [fetchRecords]);

  // Filter + paginate
  const filtered = filter === "all"
    ? records
    : records.filter((r) => r.status === filter);

  const pageCount  = Math.ceil(filtered.length / PAGE_SIZE);
  const pageItems  = filtered.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE);

  const handleFilterChange = (f: StatusFilter) => {
    setFilter(f);
    setPage(0);
  };

  // Status counts for filter pills
  const counts: Record<StatusFilter, number> = {
    all:        records.length,
    completed:  records.filter((r) => r.status === "completed").length,
    failed:     records.filter((r) => r.status === "failed").length,
    processing: records.filter((r) => r.status === "processing").length,
    pending:    records.filter((r) => r.status === "pending").length,
  };

  const filterOptions: Array<{ key: StatusFilter; label: string }> = [
    { key: "all",        label: "All" },
    { key: "completed",  label: "Done" },
    { key: "failed",     label: "Failed" },
    { key: "processing", label: "Processing" },
    { key: "pending",    label: "Pending" },
  ];

  return (
    <section>
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 mb-4">
        <div className="flex items-center gap-2">
          <Table2 className="w-4 h-4 text-indigo-400" />
          <h2 className="text-sm font-semibold text-zinc-200 uppercase tracking-widest">
            Ingestion Log
          </h2>
          {totalFetched > 0 && (
            <span className="px-2 py-0.5 rounded-md bg-zinc-800 text-xs text-zinc-500 tabular-nums">
              {totalFetched.toLocaleString()} records
            </span>
          )}
        </div>

        <div className="flex items-center gap-2">
          {/* Filter pills */}
          <div className="flex items-center gap-1 p-1 rounded-xl bg-zinc-900/60 border border-zinc-800">
            <Filter className="w-3 h-3 text-zinc-600 ml-1" />
            {filterOptions.map(({ key, label }) => (
              counts[key] > 0 || key === "all" ? (
                <button
                  key={key}
                  onClick={() => handleFilterChange(key)}
                  className={cn(
                    "px-2.5 py-1 rounded-lg text-xs font-medium transition-all",
                    filter === key
                      ? "bg-zinc-700 text-zinc-100"
                      : "text-zinc-500 hover:text-zinc-300"
                  )}
                >
                  {label}
                  {counts[key] > 0 && (
                    <span className="ml-1 tabular-nums">{counts[key]}</span>
                  )}
                </button>
              ) : null
            ))}
          </div>

          <button
            onClick={fetchRecords}
            disabled={loading}
            className="flex items-center gap-1.5 text-xs text-zinc-500 hover:text-zinc-200 transition-colors"
          >
            <RefreshCw className={cn("w-3 h-3", loading && "animate-spin")} />
          </button>
        </div>
      </div>

      {/* Error */}
      <AnimatePresence>
        {error && (
          <motion.div
            initial={{ opacity: 0, height: 0 }}
            animate={{ opacity: 1, height: "auto" }}
            exit={{ opacity: 0, height: 0 }}
            className="mb-4 px-4 py-3 rounded-xl bg-red-500/8 border border-red-500/20 text-sm text-red-400 flex items-center gap-2"
          >
            <AlertCircle className="w-4 h-4 flex-shrink-0" />
            {error}
          </motion.div>
        )}
      </AnimatePresence>

      {/* Table */}
      <div className="rounded-xl border border-zinc-800/80 overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left">
            <thead>
              <tr className="border-b border-zinc-800/80 bg-zinc-900/40">
                <th className="px-4 py-3 text-xs font-medium text-zinc-600 uppercase tracking-wider w-12">#</th>
                <th className="px-4 py-3 text-xs font-medium text-zinc-600 uppercase tracking-wider w-28">Hash</th>
                <th className="px-4 py-3 text-xs font-medium text-zinc-600 uppercase tracking-wider">Law</th>
                <th className="px-4 py-3 text-xs font-medium text-zinc-600 uppercase tracking-wider w-28">Status</th>
                <th className="px-4 py-3 text-xs font-medium text-zinc-600 uppercase tracking-wider w-32">Date</th>
                <th className="px-4 py-3 w-10" />
              </tr>
            </thead>
            <tbody>
              {loading && records.length === 0 ? (
                // Skeleton rows
                Array.from({ length: 8 }).map((_, i) => (
                  <tr key={i} className="border-b border-zinc-800/60">
                    {Array.from({ length: 6 }).map((_, j) => (
                      <td key={j} className="px-4 py-3">
                        <div className="h-4 rounded bg-zinc-800 animate-pulse" style={{ width: `${60 + j * 10}%` }} />
                      </td>
                    ))}
                  </tr>
                ))
              ) : pageItems.length > 0 ? (
                <AnimatePresence mode="popLayout">
                  {pageItems.map((record, i) => (
                    <TableRow key={record.id} record={record} index={i} />
                  ))}
                </AnimatePresence>
              ) : (
                <tr>
                  <td colSpan={6} className="px-4 py-12 text-center text-sm text-zinc-600">
                    {filter !== "all" ? `No ${filter} records found.` : "No ingestion records yet."}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>

        {/* Pagination */}
        {pageCount > 1 && (
          <div className="flex items-center justify-between px-4 py-3 border-t border-zinc-800/80 bg-zinc-900/20">
            <span className="text-xs text-zinc-600">
              {page * PAGE_SIZE + 1}–{Math.min((page + 1) * PAGE_SIZE, filtered.length)} of{" "}
              {filtered.length.toLocaleString()}
            </span>

            <div className="flex items-center gap-1">
              <button
                onClick={() => setPage((p) => Math.max(0, p - 1))}
                disabled={page === 0}
                className="flex items-center justify-center w-7 h-7 rounded-lg text-zinc-500 hover:text-zinc-200 hover:bg-zinc-800 disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
              >
                <ChevronLeft className="w-4 h-4" />
              </button>

              {/* Page numbers */}
              {Array.from({ length: Math.min(5, pageCount) }).map((_, i) => {
                const pageNum = Math.min(
                  Math.max(0, page - 2) + i,
                  pageCount - 1
                );
                return (
                  <button
                    key={pageNum}
                    onClick={() => setPage(pageNum)}
                    className={cn(
                      "w-7 h-7 rounded-lg text-xs font-medium transition-colors",
                      page === pageNum
                        ? "bg-indigo-600 text-white"
                        : "text-zinc-500 hover:text-zinc-200 hover:bg-zinc-800"
                    )}
                  >
                    {pageNum + 1}
                  </button>
                );
              })}

              <button
                onClick={() => setPage((p) => Math.min(pageCount - 1, p + 1))}
                disabled={page === pageCount - 1}
                className="flex items-center justify-center w-7 h-7 rounded-lg text-zinc-500 hover:text-zinc-200 hover:bg-zinc-800 disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
              >
                <ChevronRight className="w-4 h-4" />
              </button>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
