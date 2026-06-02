"use client";

import { useCallback, useEffect, useState } from "react";
import { motion, AnimatePresence } from "framer-motion";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Database,
  RefreshCw,
  Server,
  Wifi,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { api, ApiError } from "@/lib/api";
import type { HealthStatus } from "@/lib/types";

// ── Types ─────────────────────────────────────────────────────────────────────

interface ServiceCard {
  key:   string;
  label: string;
  icon:  React.ElementType;
}

const SERVICE_CARDS: ServiceCard[] = [
  { key: "qdrant", label: "Qdrant",          icon: Database },
  { key: "sync_registry", label: "Sync Registry", icon: Server },
];

// ── Individual service card ────────────────────────────────────────────────────

function ServiceStatusCard({
  label,
  icon: Icon,
  value,
  loading,
}: {
  label:   string;
  icon:    React.ElementType;
  value:   string | undefined;
  loading: boolean;
}) {
  const isHealthy = value === "healthy" || value === "redis" || value === "in_memory";
  const isRedis   = value === "redis";
  const isMemory  = value === "in_memory";
  const isDegraded = !isHealthy && value !== undefined;

  const statusLabel =
    isRedis   ? "Redis"
    : isMemory ? "In-Memory"
    : isHealthy ? "Healthy"
    : value ?? "—";

  const colors = isDegraded
    ? { ring: "border-amber-500/30", bg: "bg-amber-500/8",  dot: "bg-amber-500", text: "text-amber-400" }
    : { ring: "border-emerald-500/20", bg: "bg-emerald-500/5", dot: "bg-emerald-500", text: "text-emerald-400" };

  if (loading) {
    return (
      <div className="p-4 rounded-xl bg-zinc-900/60 border border-zinc-800/80 animate-pulse">
        <div className="h-4 w-16 bg-zinc-800 rounded mb-2" />
        <div className="h-6 w-20 bg-zinc-800 rounded" />
      </div>
    );
  }

  return (
    <motion.div
      initial={{ opacity: 0, y: 6 }}
      animate={{ opacity: 1, y: 0 }}
      className={cn(
        "p-4 rounded-xl border transition-colors",
        value !== undefined ? colors.ring : "border-zinc-800/80",
        value !== undefined ? colors.bg   : "bg-zinc-900/40"
      )}
    >
      <div className="flex items-center justify-between mb-3">
        <Icon className="w-4 h-4 text-zinc-500" />
        {value !== undefined && (
          <span className={cn(
            "w-2 h-2 rounded-full",
            colors.dot,
            isHealthy && "shadow-[0_0_6px_currentColor]"
          )} />
        )}
      </div>
      <p className="text-xs text-zinc-500 mb-1">{label}</p>
      <p className={cn(
        "text-sm font-semibold capitalize",
        value !== undefined ? colors.text : "text-zinc-600"
      )}>
        {statusLabel}
      </p>
    </motion.div>
  );
}

// ── Overall status banner ──────────────────────────────────────────────────────

function OverallBanner({
  status,
  loading,
  lastChecked,
}: {
  status:      string | undefined;
  loading:     boolean;
  lastChecked: Date | null;
}) {
  const isHealthy = status === "healthy";

  return (
    <div className={cn(
      "flex items-center justify-between px-5 py-4 rounded-xl border mb-4",
      loading    ? "bg-zinc-900/40 border-zinc-800"
      : isHealthy ? "bg-emerald-500/6 border-emerald-500/20"
      :             "bg-amber-500/6 border-amber-500/20"
    )}>
      <div className="flex items-center gap-3">
        {loading ? (
          <Activity className="w-5 h-5 text-zinc-600 animate-pulse" />
        ) : isHealthy ? (
          <CheckCircle2 className="w-5 h-5 text-emerald-400" />
        ) : (
          <AlertTriangle className="w-5 h-5 text-amber-400" />
        )}
        <div>
          <p className="text-sm font-semibold text-zinc-100">
            {loading ? "Checking…" : isHealthy ? "All Systems Operational" : "Degraded Service"}
          </p>
          {lastChecked && (
            <p className="text-xs text-zinc-600 mt-0.5">
              Last checked {lastChecked.toLocaleTimeString()}
            </p>
          )}
        </div>
      </div>

      {!loading && (
        <span className={cn(
          "px-3 py-1 rounded-full text-xs font-medium border",
          isHealthy
            ? "bg-emerald-500/10 border-emerald-500/30 text-emerald-400"
            : "bg-amber-500/10 border-amber-500/30 text-amber-400"
        )}>
          {status?.toUpperCase() ?? "UNKNOWN"}
        </span>
      )}
    </div>
  );
}

// ── Main component ─────────────────────────────────────────────────────────────

export function HealthGrid() {
  const [health,      setHealth]      = useState<HealthStatus | null>(null);
  const [loading,     setLoading]     = useState(false);
  const [error,       setError]       = useState<string | null>(null);
  const [lastChecked, setLastChecked] = useState<Date | null>(null);

  const fetchHealth = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await api.getHealth();
      setHealth(data);
      setLastChecked(new Date());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to fetch health");
    } finally {
      setLoading(false);
    }
  }, []);

  // Fetch on mount + every 30s
  useEffect(() => {
    fetchHealth();
    const timer = setInterval(fetchHealth, 30_000);
    return () => clearInterval(timer);
  }, [fetchHealth]);

  return (
    <section>
      {/* Section header */}
      <div className="flex items-center justify-between mb-4">
        <div className="flex items-center gap-2">
          <Activity className="w-4 h-4 text-indigo-400" />
          <h2 className="text-sm font-semibold text-zinc-200 uppercase tracking-widest">
            System Health
          </h2>
        </div>
        <button
          onClick={fetchHealth}
          disabled={loading}
          className="flex items-center gap-1.5 text-xs text-zinc-500 hover:text-zinc-200 transition-colors"
        >
          <RefreshCw className={cn("w-3 h-3", loading && "animate-spin")} />
          Refresh
        </button>
      </div>

      {/* Error */}
      <AnimatePresence>
        {error && (
          <motion.div
            initial={{ opacity: 0, height: 0 }}
            animate={{ opacity: 1, height: "auto" }}
            exit={{ opacity: 0, height: 0 }}
            className="mb-4 px-4 py-3 rounded-xl bg-red-500/8 border border-red-500/20 text-sm text-red-400"
          >
            {error}
          </motion.div>
        )}
      </AnimatePresence>

      {/* Overall banner */}
      <OverallBanner
        status={health?.status}
        loading={loading && !health}
        lastChecked={lastChecked}
      />

      {/* Service grid */}
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-3">
        {/* Overall card */}
        <ServiceStatusCard
          label="API"
          icon={Wifi}
          value={health ? health.status : undefined}
          loading={loading && !health}
        />

        {SERVICE_CARDS.map(({ key, label, icon }) => (
          <ServiceStatusCard
            key={key}
            label={label}
            icon={icon}
            value={health?.services[key]}
            loading={loading && !health}
          />
        ))}

        {/* Version card */}
        {health && (
          <motion.div
            initial={{ opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            className="p-4 rounded-xl bg-zinc-900/40 border border-zinc-800/80"
          >
            <Server className="w-4 h-4 text-zinc-600 mb-3" />
            <p className="text-xs text-zinc-500 mb-1">API Version</p>
            <p className="text-sm font-semibold text-zinc-300">
              v{health.version}
            </p>
          </motion.div>
        )}
      </div>
    </section>
  );
}
