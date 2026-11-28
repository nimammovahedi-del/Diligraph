// Diligentic runtime Worker entry point. See worker/README.md.

import { handle } from "./app.ts";
import { configFrom } from "./budget.ts";
import type { CacheLike, Deps, Env, WaitUntil } from "./types.ts";

export default {
  async fetch(request: Request, env: Env, ctx: WaitUntil): Promise<Response> {
    const cache = (globalThis as unknown as { caches?: { default?: CacheLike } }).caches?.default;
    const deps: Deps = {
      assets: env.ASSETS,
      db: env.DB,
      cache,
      keyLimiter: env.KEY_CREATE_LIMITER,
      signingKey: env.WEBHOOK_SIGNING_KEY || undefined,
      versionId: env.CF_VERSION_METADATA?.id ?? env.BUILD_ID ?? "dev",
      config: configFrom(env as unknown as Record<string, string | undefined>),
      now: () => Date.now(),
      ctx,
    };
    return handle(request, deps);
  },
};
