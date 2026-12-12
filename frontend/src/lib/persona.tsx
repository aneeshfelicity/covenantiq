"use client";
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, errMsg, getStoredPersona, getToken, storeSession } from "./api";
import type { Persona } from "./types";

interface Ctx {
  persona: Persona | null;
  token: string | null;
  personas: Persona[];
  /** increments on every persona switch; pages depend on it to refetch */
  epoch: number;
  offline: boolean;
  authError: string | null;
  switchPersona: (id: string) => Promise<void>;
}
const PersonaCtx = createContext<Ctx | null>(null);

export function PersonaProvider({ children }: { children: ReactNode }) {
  const [persona, setPersona] = useState<Persona | null>(null);
  const [token, setToken] = useState<string | null>(null);
  const [personas, setPersonas] = useState<Persona[]>([]);
  const [epoch, setEpoch] = useState(0);
  const [offline, setOffline] = useState(false);
  const [authError, setAuthError] = useState<string | null>(null);

  const switchPersona = useCallback(async (id: string) => {
    try {
      const r = await api.switchPersona(id);
      storeSession(r.token, r.persona);
      setToken(r.token); setPersona(r.persona); setAuthError(null); setOffline(false);
      setEpoch((e) => e + 1);
    } catch (e) { setAuthError(errMsg(e)); }
  }, []);

  useEffect(() => {
    let alive = true;
    const boot = async () => {
      try { await api.health(); if (alive) setOffline(false); } catch { if (alive) setOffline(true); }
      try { const p = await api.personas(); if (alive) setPersonas(p); } catch { /* handled by offline banner */ }
      const t = getToken(), sp = getStoredPersona();
      if (t && sp) { setToken(t); setPersona(sp); setEpoch((e) => e + 1); }
      else await switchPersona("maya");
    };
    boot();
    const iv = setInterval(async () => {
      try { await api.health(); setOffline((o) => { if (o) boot(); return false; }); } catch { setOffline(true); }
    }, 10000);
    return () => { alive = false; clearInterval(iv); };
  }, [switchPersona]);

  const value = useMemo(
    () => ({ persona, token, personas, epoch, offline, authError, switchPersona }),
    [persona, token, personas, epoch, offline, authError, switchPersona],
  );
  return <PersonaCtx.Provider value={value}>{children}</PersonaCtx.Provider>;
}

export function usePersona(): Ctx {
  const c = useContext(PersonaCtx);
  if (!c) throw new Error("usePersona outside PersonaProvider");
  return c;
}
