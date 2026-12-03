import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../services/api';
import {
  LiveCitizenReport,
  LiveCorridorGeoJSON,
  LiveWeatherResponse,
} from '../types/telemetry';

export interface LiveCorridorStreamState {
  geojson: LiveCorridorGeoJSON | null;
  weather: LiveWeatherResponse | null;
  citizenReports: LiveCitizenReport[];
  loading: boolean;
  error: string | null;
  isStale: boolean;
  wsConnected: boolean;
  lastUpdatedUtc: string | null;
  refreshNow: () => Promise<void>;
}

export function useLiveCorridorStream(pollIntervalMs: number = 60000): LiveCorridorStreamState {
  const [geojson, setGeojson] = useState<LiveCorridorGeoJSON | null>(null);
  const [weather, setWeather] = useState<LiveWeatherResponse | null>(null);
  const [citizenReports, setCitizenReports] = useState<LiveCitizenReport[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [wsConnected, setWsConnected] = useState<boolean>(false);
  const [lastUpdatedUtc, setLastUpdatedUtc] = useState<string | null>(null);
  const mountedRef = useRef<boolean>(true);

  const fetchAll = useCallback(async () => {
    const controller = new AbortController();
    try {
      const [geoRes, weatherRes, reportsRes] = await Promise.all([
        api.getLiveCorridorsGeoJSON(controller.signal),
        api.getLiveWeather(false, controller.signal),
        api.getLiveCitizenReports(100, controller.signal),
      ]);
      if (!mountedRef.current) return;
      setGeojson(geoRes);
      setWeather(weatherRes);
      setCitizenReports(reportsRes.reports || []);
      setError(null);
      setLastUpdatedUtc(geoRes.metadata?.generated_at_utc || new Date().toISOString());
    } catch (err) {
      if (!mountedRef.current) return;
      const msg = err instanceof Error ? err.message : 'Live telemetry stream unreachable';
      setError(msg);
    } finally {
      if (mountedRef.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    fetchAll();
    const timer = window.setInterval(fetchAll, pollIntervalMs);

    const envWsUrl = (import.meta as unknown as { env?: Record<string, string> }).env?.VITE_WS_URL;
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const wsUrl = envWsUrl || `${protocol}//${window.location.host}/ws/live-corridors`;
    let ws: WebSocket | null = null;
    let reconnectTimer: number | null = null;

    const connectWs = () => {
      try {
        ws = new WebSocket(wsUrl);
        ws.onopen = () => {
          if (mountedRef.current) setWsConnected(true);
        };
        ws.onmessage = (evt) => {
          try {
            const msg = JSON.parse(evt.data);
            if (
              msg.event === 'corridor_snapshot_updated' ||
              msg.event === 'citizen_report_created' ||
              msg.event === 'citizen_report_verified' ||
              msg.event === 'weather_source_status_changed'
            ) {
              fetchAll();
            }
          } catch {
            // ignore malformed heartbeat
          }
        };
        ws.onclose = () => {
          if (mountedRef.current) {
            setWsConnected(false);
            reconnectTimer = window.setTimeout(connectWs, 5000);
          }
        };
        ws.onerror = () => {
          ws?.close();
        };
      } catch {
        // fallback to HTTP polling
      }
    };

    connectWs();

    return () => {
      mountedRef.current = false;
      window.clearInterval(timer);
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      ws?.close();
    };
  }, [fetchAll, pollIntervalMs]);

  const isStale = Boolean(
    error ||
      geojson?.metadata?.is_stale ||
      weather?.is_stale ||
      geojson?.metadata?.weather_provenance === 'UNAVAILABLE'
  );

  return {
    geojson,
    weather,
    citizenReports,
    loading,
    error,
    isStale,
    wsConnected,
    lastUpdatedUtc,
    refreshNow: fetchAll,
  };
}
