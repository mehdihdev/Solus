# Code repository operations — SOLUSDEV-261

This supplement extends `docs/api/code-environment.md` and the existing owned Code
server. Governing documents: ADR-031/032, architecture/code-environment.md,
architecture/local-machine-actions.md and contracts/action-gate.md,
contracts/bridge-protocol.md. No HTTP route, generic command frame, new server,
contract enum or MachineServer executor is introduced. The integration-check
packet explicitly authorizes building Git reads and gated commit/push operations.
Human provenance sign-offs remain human-owned; implementation and local tests do
not constitute shipping approval.

## Frozen tool interface

All tools use the linked workspace root, never caller-selected repositories,
executables, raw argv, environment, remote URLs or configuration. Reject unknown
fields. Composed names have the `code.` prefix.

| Suffix     | Input                                                               | Result                                                                             |
| ---------- | ------------------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| git_status | `{}`                                                                | `{ok,branch,head,index_fingerprint,staged,unstaged,untracked,conflicts,truncated}` |
| git_log    | `{limit?:10}` integer 1..50                                         | `{ok,commits:[{oid,subject,authored_at}],truncated}`                               |
| git_diff   | `{scope:"staged"\|"unstaged",paths?:string[]}` max32 paths          | `{ok,diff,truncated}`                                                              |
| git_commit | `{message,expected_head,expected_index_fingerprint,dry_run?:false}` | Complete plan or execution result                                                  |
| git_push   | `{remote,branch,expected_head,expected_remote_head,dry_run?:false}` | Complete plan or execution result                                                  |

Full Git object IDs must match the repository's object format. An index fingerprint
is SHA-256 of the actual index bytes, represented as four 16-hex chunks separated
by colons. It is not a tree OID: dry-run must not create Git objects with write-tree.
Commit message is nonblank, at most 1000 characters. Remote name max64; branch
max200 and validated by Git ref-format rules. Paths max512, canonical relative
POSIX paths, no empty/dot/dot-dot/option-prefixed segments or symlinks; refuse .git.

## Boundaries and implicit execution

Only ordinary repositories whose `.git` is a real contained directory are supported
in this first slice. Refuse bare repositories, external worktree/common directories,
symlink escapes, alternate object stores, submodules and repository replacement.
Readonly observations may report conflicts; mutations refuse unmerged indexes,
detached HEAD, in-progress merge/rebase/cherry-pick and unsupported sparse indexes.

Use a verified installed Git executable from fixed trusted roots, with argv lists,
closed stdin, bounded output and a process-group timeout. No caller Git options.
Disable optional locks for observation. Scrub inherited Git configuration variables;
ignore global/system config and disable hooks, signing, editors, filesystem monitor,
external diff, textconv and external attributes. Refuse configuration enabling
unknown executable helpers or unsafe transports. Never print credential-bearing
configuration, URLs or raw error output. Short stable refusal codes become MCP
failures, not successful dictionaries.

**After validation (SOLUSDEV-326 T31).** A sandboxed command can write the linked
folder's `.git` on Linux while a tool call runs, so nothing a run reads after the
repository was validated may come from there as configuration, an attribute or a hook:

- Each `Repository` copies `.git/config` and `.git/info/exclude`, as they are at that
  moment, into a fresh `0700` directory under `~/.solus/code-info` (never granted to a
  sandboxed command), beside links to `.git/objects`, `.git/refs`, `.git/logs` and
  `.git/packed-refs`. Validation checks that copy. Every run has `GIT_DIR=<root>/.git`
  and `GIT_COMMON_DIR=<that directory>`, so Git reads the validated copy and no
  `.git/info/attributes`, `.git/hooks` or later `.git/config`. The approval fingerprint
  binds the copy. The directory is removed with the `Repository`; when it cannot be
  made the repository refuses as `runtime_unavailable`. The index, `HEAD` and the
  object and ref stores are still read from `.git`.
- Every run also has, ahead of its own arguments and outranking any configuration:
  `GIT_NO_LAZY_FETCH=1` (no promisor fetch for a missing object);
  `GIT_ALLOW_PROTOCOL=ssh` on a network run and `GIT_ALLOW_PROTOCOL=none` on every
  other (the allow-list outranks every `protocol.*` key); the fixed `GIT_SSH_COMMAND`
  on every run; `-c log.showSignature=false` (the chip read's `git log` also carries
  `--no-show-signature` on its command line); `-c hook.<event>.enabled=false` for each
  of the 28 githooks(5) events (configured hooks, which `core.hooksPath` and
  `--no-verify` do not cover); `GIT_ATTR_SOURCE=<null id>` (attributes come from the
  null tree, so no working-tree `.gitattributes` is read; see below);
  `-c diff.autoRefreshIndex=false` (a worktree diff over a
  file whose stat data is stale would otherwise rewrite `.git/index`; with it no read
  writes through `.git`); and `-c diff.ignoreSubmodules=all`.
- The null id is as long as the repository's object format (SOLUSDEV-326 T35): 40 zeros
  in a SHA-1 repository, 64 in a SHA-256 one, read with `rev-parse --show-object-format`
  when the `Repository` is made. `-c attr.tree=<40 zeros>` is not used: in a SHA-256
  repository Git drops that value without a word and reads the working tree's
  `.gitattributes` after all, so a filter driver could run outside the sandbox.
  `GIT_ATTR_SOURCE` fails closed instead: with an id of the wrong length every run that
  reads attributes exits 128 (`git_failed`). Until the format is read the id is 40
  zeros; validation's own runs (`config`, `rev-parse`, `ls-files --stage`) read no
  attributes.
- That last option is only a default: `submodule.<name>.ignore` in a `.gitmodules` (the
  working tree's, the index's or `HEAD`'s) replaces it, and Git would then run
  `git status` inside the nested repository under that repository's own configuration.
  So every `status` and `diff` run also carries `--ignore-submodules=dirty` on its
  command line, which neither `.gitmodules` nor configuration is consulted over: no run
  inspects a nested repository's working tree, on any path. `dirty` rather than `all`,
  because `all` also hides the entry itself: a nested repository entry staged after the
  last plan would then be absent from the card's staged diff. The readback (see Commit)
  reads the written tree itself and refuses an entry the card did not show. Every
  diff also carries `--submodule=short`. An accepted repository has no such entry.
- The confirmed commit's three runs (`write-tree`, `commit-tree`, `update-ref`; see
  Commit) are the only runs that write through `.git`, and Git follows a symlink at
  `.git/logs/HEAD`, a branch reflog or inside the object store. Validation refuses such
  links, but one can be planted after the last check. On Linux those runs therefore
  execute under the same Landlock helper as a sandboxed command (`landlock_exec.py`),
  with only the linked folder (and `/dev/null`) writable: a link planted in `.git`
  reaches nothing that command could not already write, the commit fails and the answer
  is `uncertain:true`. macOS needs no such step: its profile denies sandboxed commands
  every write to `.git`. Where no sandbox is available no command runs at all, and the
  commit runs as before.

Read calls have a 10-second command bound and 256KiB aggregate output bound. Returned
text is bounded to 16KiB and explicitly marked truncated. A plan is always complete:
max40 rows, fields max400 characters, with a fingerprint covering the full original
message/patch and state; a patch that cannot fit refuses rather than truncates.

## Commit

Commit only the already staged index. Never git add/reset/amend/checkout/resolve.
Preview names every staged path, the complete staged diff, message, full symbolic
branch reference, HEAD and index fingerprint. The branch reference participates in
the fingerprint and is rechecked even when two branches share the same HEAD.
Unstaged changes remain untouched. Require a nonempty index diff.
The staged diff (the card's, and `git_diff` with `scope:"staged"`) runs with its working
directory and `GIT_WORK_TREE` both set to a fresh, empty `0700` directory under
`~/.solus/code-info`, removed after the run (SOLUSDEV-326 T36). Run in the linked folder,
Git reads the staged side of a file from the working file whenever the index entry's
cached stat data matches it, and on Linux a sandboxed command can write both that file
and `.git/index`: the hunks would then be of bytes the commit does not record, under
genuine `diff --git` and `index` lines. From an empty work tree no working file stands
in for a staged blob. Git still reads the blobs named on the `index` lines without
hashing them, so a swapped loose object, or a second pack listing other bytes under the
same id, can still change the hunks. On the card the readback below binds them to the
commit; `git_diff`'s staged hunks remain unverified reads.
Revalidate complete repository identity, HEAD and index immediately before invoking
commit. Serialize owned operations and refuse existing Git locks. An external Git
client is not cooperating with the companion lock: document that final race rather
than claiming OS-level compare-and-swap.

The commit is built with plumbing, never `git commit` (SOLUSDEV-326 T35):
`write-tree`; `commit-tree -p <expected_head> -m <message> <tree>`; then
`update-ref -m "commit: <subject>" <branch ref> <new> <expected_head>`, which moves the
branch only while it still names `expected_head`. Plumbing reads no `MERGE_HEAD`,
`CHERRY_PICK_HEAD`, `REVERT_HEAD` or sequencer state: such a file written after the
last readiness check adds no parent and names no other author (`git commit` would make
`MERGE_HEAD` a second parent and take `CHERRY_PICK_HEAD`'s author). No commit hook
exists for these runs; `reference-transaction` and every other event stay disabled by
the fixed options above. Author and committer are the identity the validated
configuration copy names (`git var GIT_COMMITTER_IDENT`, read before anything is
written; when Git can name none the call refuses as `git_failed` and nothing changes).

The readback is the second check, and it runs on the new commit object before the
branch moves: exactly four headers (`tree`, one `parent` equal to `expected_head`,
`author` and `committer` both equal to that identity; no signature, encoding or other
header), the message, and a change from `expected_head` that is the one the card showed.
Its `tree` header must be the id `write-tree` printed.

The changed set is never taken from Git's diff of the two commits. Git reads a tree or blob
without hashing it and finds a commit's tree through `objects/info/commit-graph`, and on
Linux a sandboxed command can write both: a swapped tree of `expected_head` hides a
staged revert from status and the staged diff, and a forged graph entry makes the diff
of a restaged commit equal the previewed patch. So the readback reads the new commit,
`expected_head` and both trees with `cat-file <kind> <id>` and hashes every body against
its id in the repository's object format (`integrity_mismatch` otherwise), descending
only into directories whose ids differ, at most 512 tree reads. The changed set it finds
(each path with its old and new mode and blob id) must equal what the card shows: the
Staged path rows, and per file the `diff --git` line with the `index <old>..<new>`,
`old mode`, `new mode`, `new file mode` and `deleted file mode` lines of the
`--full-index` patch. Every changed blob, on both sides, is hashed against its id too;
a changed file larger than the 256KiB output bound therefore cannot be verified.

Those lines are genuine even when the card's hunks are not the commit's, so the readback
also compares the card's full patch, hunks included, byte for byte with Git's diff of
the two trees (SOLUSDEV-326 T36): the tree `expected_head` names and the tree
`write-tree` printed, given as tree ids and never commit ids, so the commit-graph is not
consulted. The readback hashes every object it reads, and that diff reads nothing else:
it runs with `GIT_OBJECT_DIRECTORY` set to a second fresh private directory holding, as
loose objects, only the bodies that hashed to their ids in this call (both commits, both
root trees, every subtree walked and every changed blob). That directory has no
`info/alternates` and the closed environment names no alternate, so `.git/objects` is
not consulted: Git picks among packs most recently used first, and in the shared store
a diff could read other bytes under a blob's id than the lone read that was hashed. An
object missing from the private store fails the run. It also runs from an empty
private work tree like the staged diff, so no working file stands in for a blob. A
card whose hunks were of any other bytes is refused before `update-ref`.

A commit that fails any of this never becomes HEAD. After `update-ref`, HEAD and the
symbolic branch are read again. Any mismatch, refusal or failed run from `write-tree`
on means an uncertain, nonretryable outcome. What stays out of reach is an object
swapped for the previews and restored before the readback hashes it.

## Push

Push one exact local commit to one explicit branch of an existing configured remote.
No force, deletion, tags, mirror, wildcard refspec, config overrides or URL input.
Preview includes credential-free destination identity, outgoing commits, local HEAD
and observed remote branch tip. Null remote tip means the explicitly previewed
branch does not exist. Refuse multiple URLs/push URLs, URL rewriting, custom remote
helpers, proxy commands and unsafe protocols. HTTPS and fixed native SSH are the
only eligible transports; credential execution must remain a fixed trusted mechanism,
never a repository helper. If supported authentication is unavailable, report that
without falling back to an arbitrary helper or changing credentials.

The initial authenticated transport is a pinned native `/usr/bin/ssh` with
`-F /dev/null`, BatchMode, StrictHostKeyChecking, ProxyCommand=none,
ClearAllForwardings, PermitLocalCommand=no and IdentityAgent=none. Permit only
`git@github.com` or `git@gitlab.com`, port22 and canonical owner/repository paths.
Use existing native default identity files and known-host records; the tool never
reads, returns or changes private keys and never adds a host key. Clear inherited
SSH agent/options. HTTPS requiring credentials is unavailable until a separate
trusted delivery mechanism exists. No arbitrary host probes from repository data.

Freshly check remote tip and local state before push. Use only a normal fast-forward
push, never force-with-lease. Refuse a moved remote tip and non-fast-forward history.
Read back remote tip after success. A timeout or failed post-write read is an uncertain
outcome, never an automatic retry. Tests use an injected disposable local transport;
production must not accept file:// or caller transport flags. Agents do not perform
live pushes under this ticket's standing instructions; the user operates that gate.

## Approval, errors and graph

Both mutations require confirmation and trusted `requires_complete_preview` policy.
`dry_run:true` returns `{ok:true,dry_run:true,preview,fingerprint}` with no filesystem
mutation. Each execution repeats the same plan/state checks. Missing/changed previews
cannot park or execute. Result includes `changed`, `exit_code`, bounded sanitized
output, read-back identities and `uncertain` when appropriate. The existing failed
Code-action recording and local change-signal seams apply; verify their coverage
when registering these operations. Final output tails are not incremental streaming.

## Execution and ownership

Sequence: publish schema → worker Git modules/tests → parent registration/gate →
independent code/Python/security review and temporary-repository proof. Worker owns
only `integrations/mcp/code/solus/git_operations.py`, `git_execution.py` and tests
`test_code_git_operations.py`, `test_code_git_execution.py`. Parent owns this plan,
roster/server/allowlist, bridge complete-preview registration and QA. Write tests first.
Do not touch ForgeTS while testing; it has an existing unresolved conflict.
