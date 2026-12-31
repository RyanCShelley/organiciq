import { NextRequest, NextResponse } from "next/server";

import { ApiError, apiFetch } from "@/lib/api";
import { auth } from "@/lib/auth";

export const dynamic = "force-dynamic";

const ID = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i;
const DATE = /^\d{4}-\d{2}-\d{2}$/;
const WRITES = new Set(["activate", "deactivate", "check", "preview", "confirm", "chat"]);

function result(value: unknown, status = 200) {
  return NextResponse.json(value, { status, headers: { "Cache-Control": "private, no-store" } });
}

async function forward(request: NextRequest, method: "GET" | "POST") {
  if (!(await auth())) return result({ detail: "Sign in to Organic IQ." }, 401);
  const params = request.nextUrl.searchParams;
  const action = params.get("action");
  const client = params.get("client");
  const asOf = params.get("as_of");
  let path = "/v2/workspace";
  if (method === "GET") {
    if (action === "eligible" && !client && !asOf) {
      path += "/eligible";
    } else if (!action && client && ID.test(client) && (!asOf || DATE.test(asOf))) {
      path += `/${client}${asOf ? `?as_of=${asOf}` : ""}`;
    } else if (action || client || asOf) {
      return result({ detail: "Invalid workspace request." }, 400);
    }
  } else {
    const site = request.headers.get("sec-fetch-site");
    if (site && site !== "same-origin") return result({ detail: "Invalid request origin." }, 403);
    if (!action || !WRITES.has(action) || !client || !ID.test(client) || asOf) {
      return result({ detail: "Invalid workspace request." }, 400);
    }
    path += `/${client}/${action}`;
  }

  let body: unknown;
  if (method === "POST" && action !== "activate" && action !== "deactivate") {
    try {
      if (!request.headers.get("content-type")?.includes("application/json")) {
        return result({ detail: "Send workspace changes as JSON." }, 415);
      }
      body = await request.json();
    } catch {
      return result({ detail: "Invalid workspace changes." }, 400);
    }
  }
  try {
    const value = await apiFetch<unknown>(path, { method, body });
    return result(value ?? null);
  } catch (error) {
    if (error instanceof ApiError && error.status < 500) {
      return result({ detail: error.message }, error.status);
    }
    return result({ detail: "The workspace could not complete this request. Try again." }, 503);
  }
}

export function GET(request: NextRequest) {
  return forward(request, "GET");
}

export function POST(request: NextRequest) {
  return forward(request, "POST");
}
