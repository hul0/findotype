#!/usr/bin/env python3
"""Build a self-contained static site distribution for Findotype.

Exports SQLite ontology data into compact static JSON bundles and wires
``index.html`` with a client-side fetch adapter (``static-api.js``) so the
entire web application can be hosted on any static host (e.g., Render Static
Site, GitHub Pages, Netlify, Cloudflare Pages) without a running Python server.
"""

import argparse
import json
import math
import shutil
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List

# Allow running directly from repository root without editable install
REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from findotype.config import DEFAULT_DB_PATH
from findotype.server.app import SWAGGER_UI_HTML
from findotype.server.openapi import get_openapi_spec
from findotype.services.ontology_service import Findotype

NUM_DISEASE_SHARDS = 64

STATIC_API_JS = r"""(function () {
  const originalFetch = window.fetch.bind(window);
  const cache = {
    stats: null,
    searchIndex: null,
    altIds: null,
    phenotypeIndex: null,
    shards: new Map(),
  };

  function jsonResponse(data, status = 200) {
    return new Response(JSON.stringify(data), {
      status,
      headers: { "Content-Type": "application/json; charset=utf-8" },
    });
  }

  function shardForId(id) {
    let sum = 0;
    for (let i = 0; i < id.length; i++) {
      sum += id.charCodeAt(i);
    }
    return String(sum % 64).padStart(2, "0");
  }

  async function fetchJson(url) {
    const res = await originalFetch(url);
    if (!res.ok) {
      throw new Error(`Failed to load ${url} (${res.status})`);
    }
    return res.json();
  }

  async function getStats() {
    if (!cache.stats) {
      cache.stats = await fetchJson("data/stats.json");
    }
    return cache.stats;
  }

  async function getSearchIndex() {
    if (!cache.searchIndex) {
      const raw = await fetchJson("data/search-index.json");
      cache.searchIndex = raw.map(([id, name, definition, synonyms]) => {
        const idLower = id.toLowerCase();
        const nameLower = name.toLowerCase();
        const defLower = definition ? definition.toLowerCase() : "";
        const syns = synonyms || [];
        const synsLower = syns.map((s) => s.toLowerCase());
        return {
          id,
          name,
          definition,
          idLower,
          nameLower,
          defLower,
          syns,
          synsLower,
          combinedLower: `${nameLower} ${defLower} ${synsLower.join(" ")}`,
        };
      });
    }
    return cache.searchIndex;
  }

  async function getAltIds() {
    if (!cache.altIds) {
      cache.altIds = await fetchJson("data/alt-ids.json");
    }
    return cache.altIds;
  }

  async function getPhenotypeIndex() {
    if (!cache.phenotypeIndex) {
      const raw = await fetchJson("data/phenotype-index.json");
      raw.symptoms = (raw.symptoms || []).map((sym) => ({
        ...sym,
        idLower: sym.id.toLowerCase(),
        nameLower: sym.name.toLowerCase(),
        synsLower: (sym.syns || []).map((s) => s.toLowerCase()),
      }));
      cache.phenotypeIndex = raw;
    }
    return cache.phenotypeIndex;
  }

  async function getDisease(rawId) {
    let id = rawId.trim();
    const altIds = await getAltIds();
    if (Object.hasOwn(altIds, id)) {
      id = altIds[id];
    }
    const shard = shardForId(id);
    if (!cache.shards.has(shard)) {
      cache.shards.set(shard, await fetchJson(`data/diseases/${shard}.json`));
    }
    const bucket = cache.shards.get(shard);
    return Object.hasOwn(bucket, id) ? bucket[id] : null;
  }

  function searchDiseases(index, query, limit) {
    const q = query.trim().toLowerCase();
    if (!q) return [];
    const tokens = q.split(/\s+/).filter(Boolean);
    const matches = [];

    for (const entry of index) {
      const { id, name, definition, idLower, nameLower, defLower, syns, synsLower, combinedLower } = entry;

      let matchType = null;
      let matchedText = name;
      let rankScore = 0;

      if (idLower === q || idLower === `doid:${q}`) {
        matchType = "EXACT_ID";
        matchedText = id;
        rankScore = 1000;
      } else if (nameLower === q) {
        matchType = "EXACT_NAME";
        matchedText = name;
        rankScore = 900;
      } else if (nameLower.startsWith(q)) {
        matchType = "PREFIX_NAME";
        matchedText = name;
        rankScore = 800 - Math.min(nameLower.length, 100);
      } else {
        let synMatch = null;
        for (let i = 0; i < synsLower.length; i++) {
          const sl = synsLower[i];
          if (sl === q) {
            synMatch = { text: syns[i], score: 750 };
            break;
          }
          if (sl.includes(q) && (!synMatch || synMatch.score < 650)) {
            synMatch = { text: syns[i], score: 650 };
          }
        }
        if (synMatch) {
          matchType = "SYNONYM";
          matchedText = synMatch.text;
          rankScore = synMatch.score;
        } else if (nameLower.includes(q)) {
          matchType = "PREFIX_NAME";
          matchedText = name;
          rankScore = 600;
        } else if (defLower.includes(q)) {
          matchType = "DEFINITION";
          matchedText = name;
          rankScore = 400;
        } else if (tokens.length > 1) {
          if (tokens.every((t) => combinedLower.includes(t))) {
            matchType = "DEFINITION";
            matchedText = name;
            rankScore = 300;
          }
        }
      }

      if (matchType) {
        matches.push({
          id,
          name,
          match_type: matchType,
          matched_text: matchedText,
          rank_score: rankScore,
          definition: definition || null,
        });
      }
    }

    matches.sort((a, b) => b.rank_score - a.rank_score || a.name.localeCompare(b.name));
    return matches.slice(0, limit);
  }

  const STOP_PHRASES = [
    /\bi have\b/gi,
    /\bi feel\b/gi,
    /\bi am experiencing\b/gi,
    /\bi'm experiencing\b/gi,
    /\bpatient presents with\b/gi,
    /\bpatient has\b/gi,
    /\bcomplaining of\b/gi,
    /\bsuffering from\b/gi,
    /\bsymptoms of\b/gi,
    /\bsymptoms include\b/gi,
    /\bsymptoms are\b/gi,
    /\band\b/gi,
    /\balso\b/gi,
    /\bwith\b/gi,
    /\bsevere\b/gi,
    /\bmild\b/gi,
    /\bacute\b/gi,
    /\bchronic\b/gi,
  ];
  const STOP_WORDS = new Set(["i", "have", "a", "an", "the", "in", "my", "is", "and"]);
  const NEGATION_PREFIX = /^(?:no|not|without|absent|denies)\s+/i;

  function extractPhrases(text) {
    let cleaned = text.toLowerCase();
    for (const pat of STOP_PHRASES) {
      cleaned = cleaned.replace(pat, ",");
    }
    const rawParts = cleaned.split(/[,;\n.+\-•]+/);
    const phrases = [];
    for (const part of rawParts) {
      let p = part.replace(/[^\w\s-]/g, "").trim();
      let negated = false;
      if (NEGATION_PREFIX.test(p)) {
        negated = true;
        p = p.replace(NEGATION_PREFIX, "").trim();
      }
      if (p.length >= 2 && !STOP_WORDS.has(p)) {
        phrases.push({ phrase: p, negated });
      }
    }
    return phrases;
  }

  function matchPhenotypes(index, query, limit) {
    const phrases = extractPhrases(query);
    const extracted = [];
    const seenTerms = new Set();

    for (const { phrase, negated } of phrases) {
      let best = null;
      for (const sym of index.symptoms) {
        if (sym.nameLower === phrase || sym.idLower === phrase) {
          best = sym;
          break;
        }
        if (!best && sym.synsLower.some((s) => s === phrase)) {
          best = sym;
        }
      }
      if (!best) {
        for (const sym of index.symptoms) {
          if (sym.nameLower.includes(phrase) || sym.synsLower.some((s) => s.includes(phrase))) {
            best = sym;
            break;
          }
        }
      }
      if (best && !seenTerms.has(best.id)) {
        seenTerms.add(best.id);
        extracted.push({ sym: best, raw: phrase, negated });
      }
    }

    const positiveExtracted = extracted.filter((e) => !e.negated);
    const negatedExtracted = extracted.filter((e) => e.negated);

    if (positiveExtracted.length === 0) {
      return {
        query,
        disclaimer:
          "Phenotype overlap scores indicate ontology symptom concordance, NOT clinical diagnostic probability or medical diagnosis. Consult a qualified healthcare professional.",
        extracted_phenotypes: extracted.map(({ sym, raw, negated }) => ({
          term_id: sym.id,
          term_name: sym.name,
          raw_text: raw,
          information_content: sym.ic,
          negated,
        })),
        candidate_diseases: [],
      };
    }

    const totalQueryIc = positiveExtracted.reduce((acc, item) => acc + item.sym.ic, 0) || 1;
    const diseaseHits = new Map();

    for (const { sym } of extracted) {
      for (const [did, src] of sym.matches) {
        if (!diseaseHits.has(did)) {
          diseaseHits.set(did, new Map());
        }
        const m = diseaseHits.get(did);
        if (!m.has(sym.id) || src === "r") {
          m.set(sym.id, src === "r" ? "relationship" : "definition");
        }
      }
    }

    const candidateDoids = new Set();
    for (const { sym } of positiveExtracted) {
      for (const [did] of sym.matches) {
        candidateDoids.add(did);
      }
    }

    const candidates = [];
    for (const did of candidateDoids) {
      const symMap = diseaseHits.get(did);
      const dInfo = Object.hasOwn(index.diseases, did) ? index.diseases[did] : null;
      if (!dInfo || !symMap) continue;

      const matched = [];
      const unmatched = [];
      const excluded = [];
      let matchedIc = 0;

      for (const { sym } of positiveExtracted) {
        if (symMap.has(sym.id)) {
          matched.push({
            id: sym.id,
            name: sym.name,
            ic: sym.ic,
            source: symMap.get(sym.id),
          });
          matchedIc += sym.ic;
        } else {
          unmatched.push({
            id: sym.id,
            name: sym.name,
            ic: sym.ic,
          });
        }
      }

      for (const { sym } of negatedExtracted) {
        if (symMap.has(sym.id)) {
          excluded.push({
            id: sym.id,
            name: sym.name,
            ic: sym.ic,
            source: symMap.get(sym.id),
          });
        }
      }

      const coverage = Math.round((matchedIc / totalQueryIc) * 1000) / 10;
      let score = (matchedIc / totalQueryIc) * (0.5 + 0.5 * (matched.length / positiveExtracted.length));
      if (excluded.length > 0) {
        score *= 0.25;
      }
      candidates.push({
        disease_id: did,
        disease_name: dInfo[0],
        score: Math.round(score * 100) / 100,
        query_coverage_pct: coverage,
        matched_count: matched.length,
        total_query_count: positiveExtracted.length,
        matched_phenotypes: matched,
        unmatched_phenotypes: unmatched,
        excluded_phenotypes: excluded,
        definition: dInfo[1] || null,
      });
    }

    candidates.sort(
      (a, b) =>
        a.excluded_phenotypes.length - b.excluded_phenotypes.length ||
        b.matched_count - a.matched_count ||
        b.score - a.score ||
        a.disease_name.localeCompare(b.disease_name)
    );

    return {
      query,
      disclaimer:
        "Phenotype overlap scores indicate ontology symptom concordance, NOT clinical diagnostic probability or medical diagnosis. Consult a qualified healthcare professional.",
      extracted_phenotypes: extracted.map(({ sym, raw, negated }) => ({
        term_id: sym.id,
        term_name: sym.name,
        raw_text: raw,
        information_content: sym.ic,
        negated,
      })),
      candidate_diseases: candidates.slice(0, limit),
    };
  }

  window.fetch = async function (input, init) {
    const urlStr = typeof input === "string" ? input : input.url;
    if (!urlStr || !urlStr.startsWith("/api/")) {
      return originalFetch(input, init);
    }

    const parsed = new URL(urlStr, window.location.origin);
    const path = parsed.pathname.replace(/\/+$/, "");

    if (path === "/api/stats") {
      return jsonResponse(await getStats());
    }

    if (path === "/api/search") {
      const q = (parsed.searchParams.get("q") || "").trim();
      if (!q) {
        return jsonResponse({ error: "Missing query parameter 'q'" }, 400);
      }
      const rawLimit = parsed.searchParams.get("limit") || "20";
      const parsedLimit = Number(rawLimit);
      if (!Number.isInteger(parsedLimit)) {
        return jsonResponse({ error: "Invalid 'limit' parameter; must be an integer" }, 400);
      }
      const limit = Math.max(1, Math.min(100, parsedLimit));
      const index = await getSearchIndex();
      return jsonResponse(searchDiseases(index, q, limit));
    }

    if (path === "/api/match") {
      const symptoms = (parsed.searchParams.get("symptoms") || "").trim();
      const rawLimit = parsed.searchParams.get("limit") || "10";
      const parsedLimit = Number(rawLimit);
      if (!Number.isInteger(parsedLimit)) {
        return jsonResponse({ error: "Invalid 'limit' parameter; must be an integer" }, 400);
      }
      const limit = Math.max(1, Math.min(100, parsedLimit));
      const index = await getPhenotypeIndex();
      return jsonResponse(matchPhenotypes(index, symptoms, limit));
    }

    if (path.startsWith("/api/diseases/")) {
      const rawId = decodeURIComponent(path.slice("/api/diseases/".length).split("/")[0]);
      const disease = await getDisease(rawId);
      if (!disease) {
        return jsonResponse({ error: `Disease not found: ${rawId}` }, 404);
      }
      return jsonResponse(disease);
    }

    return jsonResponse({ error: `Endpoint not available in static mode: ${path}` }, 404);
  };
})();
"""


def _shard_for_id(entity_id: str) -> str:
    """Compute deterministic shard index matching static-api.js."""
    return f"{sum(ord(c) for c in entity_id) % NUM_DISEASE_SHARDS:02d}"


def _write_json(path: Path, payload: Any) -> None:
    """Write compact JSON to disk, creating parent directories as needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, separators=(",", ":"), ensure_ascii=False)


def build_static_site(db_path: Path, out_dir: Path) -> Dict[str, Any]:
    """Export Findotype SQLite database into a static site bundle in ``out_dir``."""
    if not db_path.exists():
        raise FileNotFoundError(
            f"Database not found at {db_path}. Run 'findotype download-db' first."
        )

    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir = out_dir / "data"
    diseases_dir = data_dir / "diseases"
    diseases_dir.mkdir(parents=True, exist_ok=True)

    with Findotype(db_path=db_path) as engine:
        conn = engine.connection
        cursor = conn.cursor()

        # 1. Stats bundle (/api/stats)
        stats = engine.get_stats()
        kb_meta = engine.get_knowledge_base_metadata()
        datasets = engine.get_datasets()
        stats_payload = {
            "knowledge_base": {
                "name": kb_meta.name,
                "schema_version": kb_meta.schema_version,
            },
            "datasets": [
                {
                    "name": d.dataset_name,
                    "version": d.dataset_version,
                    "release_date": d.release_date,
                    "license": d.license,
                    "root_term": d.root_term,
                    "source_uri": d.source_uri,
                    "source_sha256": d.source_sha256,
                    "imported_at": d.imported_at,
                }
                for d in datasets
            ],
            "counts": {
                "entities": stats.total_entities,
                "diseases": stats.total_diseases,
                "synonyms": stats.total_synonyms,
                "definitions": stats.total_definitions,
                "cross_references": stats.total_xrefs,
                "relationships": stats.total_relationships,
                "subsets": stats.total_subsets,
                "alt_ids": stats.total_alt_ids,
            },
            "namespaces": stats.entity_namespaces,
            "top_predicates": stats.top_predicates,
            "top_xref_databases": stats.top_xref_databases,
        }
        _write_json(data_dir / "stats.json", stats_payload)

        # 2. Load bulk entity tables for fast export
        cursor.execute(
            """
            SELECT e.id, e.name, e.uri, e.namespace, e.is_obsolete, d.definition
            FROM entities e
            LEFT JOIN definitions d ON e.id = d.entity_id
            WHERE e.namespace = 'DOID' OR e.id LIKE 'DOID:%'
            ORDER BY e.id;
            """
        )
        disease_rows = cursor.fetchall()

        synonyms_by_id: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        cursor.execute(
            "SELECT entity_id, synonym, scope, synonym_type FROM synonyms WHERE entity_id LIKE 'DOID:%';"
        )
        for eid, syn, scope, stype in cursor.fetchall():
            synonyms_by_id[eid].append({"synonym": syn, "scope": scope, "type": stype})

        xrefs_by_id: Dict[str, List[Dict[str, str]]] = defaultdict(list)
        cursor.execute(
            "SELECT entity_id, db, accession, full_reference FROM cross_references WHERE entity_id LIKE 'DOID:%';"
        )
        for eid, db_name, acc, full_ref in cursor.fetchall():
            xrefs_by_id[eid].append({"db": db_name, "accession": acc, "full": full_ref})

        parents_by_id: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        children_by_id: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        rels_by_id: Dict[str, List[Dict[str, str]]] = defaultdict(list)

        cursor.execute(
            """
            SELECT r.subject_id, s_ent.name, r.predicate_id, r.predicate_label, r.object_id, o_ent.name
            FROM relationships r
            LEFT JOIN entities s_ent ON r.subject_id = s_ent.id
            LEFT JOIN entities o_ent ON r.object_id = o_ent.id
            WHERE r.subject_id LIKE 'DOID:%' OR r.object_id LIKE 'DOID:%';
            """
        )
        for sid, sname, pid, plabel, oid, oname in cursor.fetchall():
            if sid.startswith("DOID:"):
                rels_by_id[sid].append(
                    {
                        "subject_id": sid,
                        "subject_name": sname,
                        "predicate_id": pid,
                        "predicate_label": plabel,
                        "object_id": oid,
                        "object_name": oname,
                    }
                )
                if pid in ("is_a", "rdfs:subClassOf"):
                    parents_by_id[sid].append(
                        {
                            "id": oid,
                            "name": oname or oid,
                            "predicate": pid,
                            "predicate_label": plabel,
                            "depth": 1,
                        }
                    )
            if oid.startswith("DOID:") and pid in ("is_a", "rdfs:subClassOf"):
                children_by_id[oid].append(
                    {
                        "id": sid,
                        "name": sname or sid,
                        "predicate": pid,
                        "predicate_label": plabel,
                        "depth": 1,
                    }
                )

        # 3. Search index + sharded disease payloads
        search_index: List[List[Any]] = []
        shards: Dict[str, Dict[str, Any]] = defaultdict(dict)
        disease_lookup: Dict[str, List[Any]] = {}

        for did, name, uri, ns, is_obs, definition in disease_rows:
            syns = synonyms_by_id.get(did, [])
            search_index.append(
                [did, name, definition or "", [s["synonym"] for s in syns]]
            )
            disease_lookup[did] = [name, definition]

            shards[_shard_for_id(did)][did] = {
                "id": did,
                "name": name,
                "uri": uri,
                "namespace": ns,
                "is_obsolete": bool(is_obs),
                "definition": {"text": definition, "sources": []},
                "synonyms": syns,
                "cross_references": xrefs_by_id.get(did, []),
                "subsets": [],
                "parents": parents_by_id.get(did, []),
                "children": children_by_id.get(did, []),
                "relationships": rels_by_id.get(did, []),
            }

        _write_json(data_dir / "search-index.json", search_index)
        for shard_id, bucket in shards.items():
            _write_json(diseases_dir / f"{shard_id}.json", bucket)

        # 4. Alternate IDs mapping
        cursor.execute(
            "SELECT alt_id, entity_id FROM alt_ids WHERE entity_id LIKE 'DOID:%';"
        )
        alt_ids_map = {alt_id: eid for alt_id, eid in cursor.fetchall()}
        _write_json(data_dir / "alt-ids.json", alt_ids_map)

        # 5. Phenotype index (/api/match)
        total_diseases = max(1, len(disease_rows))
        cursor.execute(
            """
            SELECT e.id, e.name
            FROM entities e
            WHERE e.namespace IN ('HP', 'SYMP')
            ORDER BY e.id;
            """
        )
        pheno_entities = cursor.fetchall()

        pheno_syns: Dict[str, List[str]] = defaultdict(list)
        cursor.execute(
            """
            SELECT s.entity_id, s.synonym
            FROM synonyms s
            JOIN entities e ON s.entity_id = e.id
            WHERE e.namespace IN ('HP', 'SYMP');
            """
        )
        for eid, syn in cursor.fetchall():
            pheno_syns[eid].append(syn)

        cursor.execute(
            """
            SELECT r.object_id, r.subject_id
            FROM relationships r
            WHERE r.subject_id LIKE 'DOID:%'
              AND (r.predicate_label LIKE '%symptom%' OR r.predicate_label LIKE '%phenotype%');
            """
        )
        rel_matches: Dict[str, set] = defaultdict(set)
        for oid, sid in cursor.fetchall():
            rel_matches[oid].add(sid)

        # Group equivalent HP/SYMP IDs by lowercase term name so both namespaces merge cleanly
        name_to_ids: Dict[str, List[str]] = defaultdict(list)
        for pid, pname in pheno_entities:
            name_to_ids[pname.lower()].append(pid)

        symptoms_export: List[Dict[str, Any]] = []
        matched_disease_ids: set = set()
        seen_names: set = set()

        for pid, pname in pheno_entities:
            pname_lower = pname.lower()
            if pname_lower in seen_names:
                continue
            seen_names.add(pname_lower)

            equiv_ids = name_to_ids[pname_lower]
            doid_sources: Dict[str, str] = {}
            for eq_id in equiv_ids:
                for did in rel_matches.get(eq_id, ()):
                    doid_sources[did] = "r"

            if not doid_sources:
                continue

            matched_disease_ids.update(doid_sources.keys())
            ic = round(-math.log((len(doid_sources) + 1) / (total_diseases + 1)), 4)

            syns_merged = []
            for eq_id in equiv_ids:
                syns_merged.extend(pheno_syns.get(eq_id, []))

            symptoms_export.append(
                {
                    "id": pid,
                    "name": pname,
                    "syns": sorted(set(syns_merged)),
                    "ic": ic,
                    "matches": [[did, src] for did, src in doid_sources.items()],
                }
            )

        pheno_diseases = {
            did: disease_lookup[did]
            for did in matched_disease_ids
            if did in disease_lookup
        }
        _write_json(
            data_dir / "phenotype-index.json",
            {
                "total_diseases": total_diseases,
                "diseases": pheno_diseases,
                "symptoms": symptoms_export,
            },
        )

    # 6. HTML, static-api.js, OpenAPI spec, and Swagger UI
    template_path = REPO_ROOT / "src" / "findotype" / "server" / "templates" / "index.html"
    html = template_path.read_text(encoding="utf-8")
    injection = '  <script src="static-api.js"></script>\n  <script>'
    if "  <script>" not in html:
        raise RuntimeError("Could not locate inline <script> tag in index.html")
    html = html.replace("  <script>", injection, 1)

    (out_dir / "index.html").write_text(html, encoding="utf-8")
    (out_dir / "static-api.js").write_text(STATIC_API_JS, encoding="utf-8")
    _write_json(out_dir / "openapi.json", get_openapi_spec())

    docs_dir = out_dir / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    (docs_dir / "index.html").write_text(SWAGGER_UI_HTML, encoding="utf-8")

    return {
        "out_dir": str(out_dir),
        "diseases": len(disease_rows),
        "symptoms": len(symptoms_export),
        "shards": len(shards),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build static site bundle for Findotype (Render Static Site, GitHub Pages, etc.)."
    )
    parser.add_argument(
        "--db",
        default=str(DEFAULT_DB_PATH),
        help=f"Path to SQLite database (default: {DEFAULT_DB_PATH})",
    )
    parser.add_argument(
        "--out",
        default="dist",
        help="Output directory for static assets (default: dist)",
    )
    args = parser.parse_args()

    summary = build_static_site(Path(args.db), Path(args.out))
    print(
        f"Built static site in {summary['out_dir']}: "
        f"{summary['diseases']} diseases across {summary['shards']} shards, "
        f"{summary['symptoms']} indexed symptom terms."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
