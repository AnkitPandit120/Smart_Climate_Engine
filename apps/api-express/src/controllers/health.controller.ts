import { Request, Response } from "express";
import { pool } from "../db/pool.js";
import { redis } from "../config/redis.js";
import { HealthStatus } from "../types/index.js";
import { pingCacheSafely } from "../lib/safe-cache.js";

export interface HealthDeps {
  db: { query(text: string): Promise<unknown> };
  cache: { ping(): Promise<unknown> };
  cacheTimeoutMs?: number;
}

export function createHealthHandler(deps: HealthDeps) {
  return async function getHealth(_req: Request, res: Response): Promise<void> {
    const services: Record<string, "up" | "down"> = {};

    try {
      await deps.db.query("SELECT 1");
      services.database = "up";
    } catch {
      services.database = "down";
    }

    services.redis = (await pingCacheSafely(deps.cache, deps.cacheTimeoutMs))
      ? "up"
      : "down";

    const databaseUp = services.database === "up";
    const allHealthy = databaseUp && services.redis === "up";

    const payload: HealthStatus = {
      status: allHealthy ? "healthy" : databaseUp ? "degraded" : "unhealthy",
      version: process.env.npm_package_version ?? "0.1.0",
      services,
      timestamp: new Date().toISOString(),
    };

    res.status(databaseUp ? 200 : 503).json(payload);
  };
}

export const getHealth = createHealthHandler({ db: pool, cache: redis });