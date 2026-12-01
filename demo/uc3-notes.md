# UC3 — Lecture notes shared with a classmate

A student keeps notes organized by course and topic and shares them with a
classmate. This scenario is about **hierarchy**: the data plane is a tree of
LDP containers, and the share covers the course folders, which the classmate
can narrow to one branch — while the tree itself stays invisible to the
consumer.

## Setup

A seeded pod (see [the tour](README.md#the-five-minute-tour)):

```sh
# both terminals at the repository root
LDP_ADMIN_TOKEN=devtoken uv run python -m ldp_personal_store.main   # terminal 1
ADMIN=devtoken ./test_data/seed.sh                                  # terminal 2
. test_data/tokens.env
```

The seed created five notes across two course containers, a `lecture-notes`
view with an optional `lecture` parameter that narrows it to one course
container, and
`CLASSMATE_TOKEN`, whose policy simply expires at a fixed instant
(`pod:expiresAt` 2030-01-01).

## Owner: the hierarchy is plain LDP

Organization is nothing view-specific — containers inside containers, listed
by `ldp:contains`, traversable by any LDP-aware client:

```sh
curl http://localhost:8000/notes/ -H "Authorization: Bearer $ADMIN"
```

```turtle
<http://localhost:8000/notes/> a ldp:BasicContainer ;
    ldp:contains <http://localhost:8000/notes/algorithms/>,
        <http://localhost:8000/notes/linear-algebra/> .
```

## Consumer: browse, then narrow

Without parameters the view returns every note in full — title, topic, date,
text — and the course container each belongs to:

```sh
curl http://localhost:8000/.engine/views/lecture-notes \
  -H "Authorization: Bearer $CLASSMATE_TOKEN"
```

```turtle
<http://localhost:8000/notes/linear-algebra/eigenvalues>
    dct:title "Eigenvalues and diagonalization" ;
    note:topic "spectral-theory" ;
    dct:created "2026-04-21" ;
    note:course <http://localhost:8000/notes/linear-algebra/> ;
    note:text "An eigenvector of A is a nonzero v with Av = lv. ..." .

# ...and the four other notes, from both courses.
```

The `note:course` values are exactly what the optional `lecture` parameter
takes. Passing one narrows the result to that course:

```sh
curl -G http://localhost:8000/.engine/views/lecture-notes \
  -H "Authorization: Bearer $CLASSMATE_TOKEN" \
  --data-urlencode "lecture=http://localhost:8000/notes/linear-algebra/"
```

The three linear-algebra notes arrive; the algorithms notes do not — the
parameter binds `?lecture`, so the `WHERE` clause matches only notes whose
`note:course` is the requested container. The grant's policy allows one
delivery every 5 seconds, so wait that long between the two requests.

## What the scope means — and what it does not

Two boundaries are worth separating, because they are enforced by different
things.

**The hierarchy is never exposed.** The consumer cannot browse the tree or
touch a note directly — the storage surface answers `401` to their token, on
the container listing and on every resource in it:

```sh
curl -sS -o /dev/null -w "HTTP %{http_code}\n" \
  http://localhost:8000/notes/ -H "Authorization: Bearer $CLASSMATE_TOKEN"
# HTTP 401
```

The only reachable form of a note is the gated URL the view's result carries.

**The parameter narrows; the template decides.** This seeded view
deliberately shares the whole notes collection: the owner's decision was "all
of my courses", and `lecture` is declared `pod:optional true` because leaving
it out yields exactly that already-shared whole. A parameter whose omission
would *widen* the share past what the owner meant must stay required, or not
be a parameter at all. An owner who wants to pin the share to a single course
authors the view with the folder inlined in the `CONSTRUCT` template — the
template, not the parameter, is the boundary of what a grant can ever reach.
The [UC1 walkthrough](uc1-calendar.md) shows exactly that authoring step with
the work calendar, and the [UC5 page](uc5-reading-list.md) the same with a
fixed curation tag.
