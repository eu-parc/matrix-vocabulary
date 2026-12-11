#!/usr/bin/env python3
"""Export a PARC vocabulary from the nanopub network as one RDF file.

For each vocabulary it writes one Turtle file:

  - the vocabulary's own metadata: the assertion of its current definition, i.e. the newest
    validated declaration of the vocabulary as a maintained resource, which is the one Nanodash
    uses (query get-maintained-resources);
  - every approved term, as Nanodash's vocabulary page lists them (query
    get-approved-terms-of-an-ontology-from-space-members), each with the assertion of its
    current nanopub, unchanged.

Added on top: vann:preferredNamespaceUri (from gen:hasNamespace), and owl:versionInfo and
dct:modified, both the newest date among the definition and the terms. Re-running without
changes on the network gives the same file.

Needs only Python with rdflib and access to the public query service (query.knowledgepixels.com,
the one Nanodash uses), no keys. In the eu-parc vocabulary repos, the Pages workflow runs it and
publishes the file next to the vocabulary browser.

Usage:
  python3 scripts/export_vocabulary_rdf.py [--out DIR] [matrix] [biochem] [indicator]
      -> DIR/<vocabulary>/vocabulary.ttl (default DIR: tmp/vocab-export)
  python3 scripts/export_vocabulary_rdf.py matrix --output FILE
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import DCTERMS, OWL, RDF, RDFS, XSD

ROOT = Path(__file__).resolve().parent.parent
QUERY_API = "https://query.knowledgepixels.com/api"
FULL_REPO = "https://query.knowledgepixels.com/repo/full"
MAINTAINED_QUERY = "RAEdX-wzz7vfswC5Y6sbL7XeUyJrL2BKT-luDHPZZpmRY/get-maintained-resources"
APPROVED_QUERY = "RA2n2ScNt4BMg-G2irLIMF6YG9g3iUY4JSKI2rWdikvcY/get-approved-terms-of-an-ontology-from-space-members"

GEN = Namespace("https://w3id.org/kpxl/gen/terms/")
VANN = Namespace("http://purl.org/vocab/vann/")
PREFIXES = {
    "rdf": RDF, "rdfs": RDFS, "xsd": XSD, "owl": OWL, "dct": DCTERMS, "gen": GEN, "vann": VANN,
    "skos": Namespace("http://www.w3.org/2004/02/skos/core#"),
    "schema": Namespace("http://schema.org/"),
    "dcat": Namespace("http://www.w3.org/ns/dcat#"),
    "doap": Namespace("http://usefulinc.com/ns/doap#"),
    "foaf": Namespace("http://xmlns.com/foaf/0.1/"),
    "iadopt": Namespace("https://w3id.org/iadopt/ont/"),
    "peh": Namespace("https://w3id.org/peh/terms/"),
    "obo": Namespace("http://purl.obolibrary.org/obo/"),
}

VOCABULARIES = {
    "matrix": "https://w3id.org/spaces/chemical-exposome-matrix/r/vocabulary",
    "biochem": "https://w3id.org/spaces/biochementity/r/vocabulary",
    "indicator": "https://w3id.org/spaces/chemical-exposome-indicator/r/vocabulary",
}


def get(url: str, accept: str, data: dict | None = None, attempts: int = 3) -> bytes:
    body = urllib.parse.urlencode(data).encode() if data else None
    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(url, data=body, headers={"Accept": accept})
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                return resp.read()
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == attempts:
                raise
            print(f"retrying after: {e}", file=sys.stderr)
            time.sleep(30 * attempt)


def api(query: str, **params: str) -> list[dict]:
    url = f"{QUERY_API}/{query}" + ("?" + urllib.parse.urlencode(params) if params else "")
    return json.loads(get(url, "application/json"))["results"]["bindings"]


def assertions(np_uris: list[str], batch: int = 200) -> Graph:
    """The union of the assertion graphs of the given nanopubs."""
    g = Graph()
    for i in range(0, len(np_uris), batch):
        values = " ".join(f"<{u}>" for u in np_uris[i : i + batch])
        q = ("prefix np: <http://www.nanopub.org/nschema#> construct { ?s ?p ?o } where { "
             f"values ?np {{ {values} }} graph <http://purl.org/nanopub/admin/graph> {{ ?np np:hasAssertion ?a }} "
             "graph ?a { ?s ?p ?o } }")
        g.parse(data=get(FULL_REPO, "text/turtle", {"query": q}), format="turtle")
    return g


def current_definition(vocabulary: str) -> tuple[str, str]:
    """(nanopub, date) of the newest validated declaration, as Nanodash's MaintainedResourceRepository picks it."""
    rows = [r for r in api(MAINTAINED_QUERY) if r["resource"]["value"] == vocabulary]
    if not rows:
        sys.exit(f"no maintained-resource declaration found for {vocabulary}")
    newest = max(rows, key=lambda r: (r["date"]["value"], r["np"]["value"]))
    return newest["np"]["value"], newest["date"]["value"]


def new_graph(prefixes: dict | None = None) -> Graph:
    g = Graph(bind_namespaces="none")
    for prefix, ns in (prefixes or PREFIXES).items():
        g.bind(prefix, ns, override=True, replace=True)
    return g


def export(key: str, path: Path) -> None:
    vocabulary = VOCABULARIES[key]
    vocab = URIRef(vocabulary)
    definition_np, definition_date = current_definition(vocabulary)
    rows = api(APPROVED_QUERY, ontology=vocabulary)
    terms = {r["term"]["value"]: r["np"]["value"] for r in rows}

    g = new_graph()
    g += assertions([definition_np])
    if (vocab, RDF.type, OWL.Ontology) not in g:
        sys.exit(f"{definition_np} does not declare {vocabulary} an owl:Ontology")
    term_graph = assertions(sorted(set(terms.values())))
    missing = [t for t in terms if (URIRef(t), None, None) not in term_graph]
    if missing:
        sys.exit(f"{len(missing)} approved terms have no statements, e.g. {missing[0]}")
    g += term_graph

    prefixes = dict(PREFIXES)
    for ns in g.objects(vocab, GEN.hasNamespace):
        g.add((vocab, VANN.preferredNamespaceUri, Literal(str(ns))))
        prefix = g.value(vocab, VANN.preferredNamespacePrefix)
        if prefix:
            prefixes[str(prefix)] = Namespace(str(ns))
    dates = [definition_date] + [r["last_modified"]["value"] for r in rows if "last_modified" in r]
    modified = max(dates)[:10]
    g.add((vocab, OWL.versionInfo, Literal(modified)))
    g.add((vocab, DCTERMS.modified, Literal(modified, datatype=XSD.date)))

    path.parent.mkdir(parents=True, exist_ok=True)
    # The vocabulary's own description first, then the terms (each part sorted by the serializer),
    # with the prefix lines of both parts once at the top.
    head, rest = new_graph(prefixes), new_graph(prefixes)
    for t in g:
        (head if t[0] == vocab else rest).add(t)
    prefix_lines, bodies = set(), []
    for part in (head, rest):
        lines = part.serialize(format="turtle").splitlines()
        prefix_lines |= {l for l in lines if l.startswith("@prefix")}
        bodies.append("\n".join(l for l in lines if not l.startswith("@prefix")).strip("\n"))
    generated = sorted(l for l in prefix_lines if re.match(r"@prefix ns\d+:", l))
    if generated:
        sys.exit(f"{key}: add a prefix to PREFIXES for {generated[0]}")
    comment = (f"# {g.value(vocab, RDFS.label)}: exported from the nanopub network.\n"
               f"# Vocabulary metadata from {definition_np}; {len(terms)} approved terms, each from its current nanopub.\n"
               "# Generated by scripts/export_vocabulary_rdf.py; do not edit by hand.\n\n")
    text = comment + "\n".join(sorted(prefix_lines)) + "\n\n" + "\n\n".join(b for b in bodies if b) + "\n"
    path.write_text(text, encoding="utf-8")
    check = Graph().parse(data=text, format="turtle")
    if len(check) != len(g):
        sys.exit(f"{key}: the written file has {len(check)} triples instead of {len(g)}")
    print(f"{key}: {len(terms)} terms, {len(g)} triples, version {modified} -> {path}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("vocab", nargs="*", help=f"one or more of {', '.join(VOCABULARIES)} (default: all)")
    ap.add_argument("--out", type=Path, default=ROOT / "tmp" / "vocab-export", help="writes DIR/<vocabulary>/vocabulary.ttl")
    ap.add_argument("--output", type=Path, help="the file to write, for exactly one vocabulary")
    args = ap.parse_args()
    unknown = [v for v in args.vocab if v not in VOCABULARIES]
    if unknown:
        ap.error(f"unknown vocabulary: {', '.join(unknown)}")
    if args.output and len(args.vocab) != 1:
        ap.error("--output needs exactly one vocabulary")
    for key in args.vocab or VOCABULARIES:
        export(key, args.output or args.out / key / "vocabulary.ttl")


if __name__ == "__main__":
    main()
