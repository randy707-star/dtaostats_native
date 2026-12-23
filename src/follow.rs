//! `follow`: finalized blocks, whole, with their transactions, through this build's runtime.
//!
//! The strongest check of a build against the chain. For each block: the runtime starts it with the
//! chain's own header, applies every transaction in the chain's order and ends it. The header it
//! ends with must be the chain's header, byte for byte, but for the author's seal. That header holds
//! the state root, a hash over every storage value of the chain, so two equal headers mean that
//! every value is equal. As a second look, each value the block wrote is read from the node and compared.
//!
//! The chain's state is far too large to load. This mode holds the part of the state trie that the
//! blocks touch: a node of the trie that is missing is asked for when it is needed, at the block before,
//! and proves itself by its hash. After a block its own new nodes stay, so from the second block on
//! the run goes on from the state it has computed itself.
//!
//! The program has no network code. It asks for what it needs on stdout, one JSON line each, and reads
//! the answer from stdin; tools/loop/follow.py stands on the other side and asks the node:
//!   {"block": true}                    the next block: {"number", "parent_state_root", "header", "extrinsics"},
//!                                      or null at the end
//!   {"proof": [key, ...]}              the trie nodes on the way to these keys, at the block before
//!   {"first": prefix, "after": key}    the first key with this prefix (after a key), at the block before
//!   {"values": [key, ...]}             the values at the block itself, in the same order
//!                                      (each of these three also with "child": key, for a child trie, where a
//!                                      contract keeps its storage)
//!   {"done": {...}}                    the result of a block

use super::*;
use frame_support::dispatch::GetDispatchInfo as _;
use node_subtensor_runtime::{ChainContext, Executive, UncheckedExtrinsic as Transaction};
use sp_core::storage::ChildInfo;
use sp_runtime::{StateVersion, generic, traits::{Applyable as _, BlakeTwo256, Checkable as _, Header as _}};
use sp_state_machine::{
    Backend, BackendTransaction, Ext, IterArgs, OverlayedChanges, StateMachineStats, StorageIterator, TrieBackend, TrieBackendBuilder,
    TrieBackendStorage, UsageInfo,
};
use sp_trie::MerkleValue;
use std::collections::HashMap;
use std::io::BufRead as _;

type Hash = sp_core::H256;

/// One question to the other side, and its answer.
fn ask(question: Value) -> Value {
    println!("{question}");
    std::io::stdout().flush().expect("stdout");
    let mut line = String::new();
    if std::io::stdin().lock().read_line(&mut line).expect("stdin") == 0 {
        std::process::exit(2); // the other side has gone, and says why
    }
    serde_json::from_str(&line).unwrap_or_else(|e| panic!("the answer to a question is not JSON ({e})"))
}

fn bytes(v: &Value) -> Option<Vec<u8>> {
    v.as_str().map(unhex)
}

/// What the running read is about, to ask for the right nodes when one is missing: the child trie (None = the state
/// itself), the key, and whether the key after it is read.
#[derive(Clone, Default)]
struct Want {
    child: Option<ChildInfo>,
    key: Option<Vec<u8>>,
    next: bool,
}

/// The nodes of the state trie that are known, each under its hash.
struct Nodes {
    ask: Box<dyn Fn(Value) -> Value + Send + Sync>,
    known: Mutex<HashMap<Hash, Vec<u8>>>,
    want: Mutex<Want>,
    asked: AtomicU64,
}

impl Nodes {
    fn new(ask: impl Fn(Value) -> Value + Send + Sync + 'static) -> Self {
        Self { ask: Box::new(ask), known: Mutex::default(), want: Mutex::default(), asked: AtomicU64::new(0) }
    }
    fn has(&self, h: &Hash) -> Option<Vec<u8>> {
        self.known.lock().unwrap().get(h).cloned()
    }
    fn add(&self, node: Vec<u8>) {
        self.known.lock().unwrap().insert(sp_io::hashing::blake2_256(&node).into(), node);
    }
    fn want(&self, child: Option<&ChildInfo>, key: Option<&[u8]>, next: bool) {
        *self.want.lock().unwrap() = Want { child: child.cloned(), key: key.map(<[u8]>::to_vec), next };
    }
    fn question(&self, mut q: Value, child: Option<&ChildInfo>) -> Value {
        self.asked.fetch_add(1, Ordering::Relaxed);
        if let Some(c) = child {
            q["child"] = json!(tohex(&c.prefixed_storage_key()));
        }
        (self.ask)(q)
    }
    /// The nodes on the way to these keys.
    fn proof(&self, keys: &[Vec<u8>], child: Option<&ChildInfo>) {
        for part in keys.chunks(1000) {
            let nodes = self.question(json!({"proof": part.iter().map(|k| tohex(k)).collect::<Vec<_>>()}), child);
            nodes.as_array().into_iter().flatten().filter_map(bytes).for_each(|n| self.add(n));
        }
    }
    fn first(&self, prefix: &[u8], after: Option<&[u8]>, child: Option<&ChildInfo>) -> Option<Vec<u8>> {
        bytes(&self.question(json!({"first": tohex(prefix), "after": after.map(tohex)}), child))
    }
}

impl TrieBackendStorage<BlakeTwo256> for Nodes {
    fn get(&self, h: &Hash, (path, half): (&[u8], Option<u8>)) -> Result<Option<Vec<u8>>, String> {
        if let Some(n) = self.has(h) {
            return Ok(Some(n));
        }
        let want = self.want.lock().unwrap().clone();
        let child = want.child.as_ref();
        if let Some(k) = want.key {
            let next = if want.next { self.first(&[], Some(&k), child) } else { None };
            self.proof(&[Some(k), next].into_iter().flatten().collect::<Vec<_>>(), child);
            self.want.lock().unwrap().key = None;
            if let Some(n) = self.has(h) {
                return Ok(Some(n));
            }
        }
        // The node stands on no way asked for: a neighbour that moves up when a key goes. Any key below it shows it.
        // `path` and `half` (4 more bits) say where it stands; in a child trie the trie's own name stands before.
        let path = child.and_then(|c| path.strip_prefix(c.keyspace())).unwrap_or(path);
        let after = half.filter(|x| *x > 0).map(|x| [path, &[x - 1], &[0xff; 200][..]].concat());
        if let Some(k) = self.first(path, after.as_deref(), child) {
            self.proof(&[k], child);
        }
        Ok(self.has(h))
    }
}

/// The chain's state at the block before, over the nodes that are known.
struct State<'a> {
    nodes: &'a Nodes,
    trie: TrieBackend<&'a Nodes, BlakeTwo256>,
}

impl std::fmt::Debug for State<'_> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("State")
    }
}

impl State<'_> {
    fn key(&self, k: &[u8]) -> &Self {
        self.nodes.want(None, Some(k), false);
        self
    }
    fn child(&self, c: &ChildInfo, k: &[u8]) -> &Self {
        self.nodes.want(Some(c), Some(k), false);
        self
    }
}

/// Keys in order, one next-key read each.
struct Keys {
    prefix: Vec<u8>,
    at: Vec<u8>,
    inclusive: bool,
    child: Option<ChildInfo>,
    complete: bool,
}

impl<'a> StorageIterator<BlakeTwo256> for KeysOf<'a> {
    type Backend = State<'a>;
    type Error = String;
    fn next_key(&mut self, s: &State<'a>) -> Option<Result<Vec<u8>, String>> {
        let k = &mut self.0;
        let read = |at: &[u8]| match &k.child {
            None => s.storage(at).map(|v| v.is_some()),
            Some(c) => s.child_storage(c, at).map(|v| v.is_some()),
        };
        let next = match std::mem::take(&mut k.inclusive).then(|| read(&k.at)) {
            Some(Ok(true)) => Ok(Some(k.at.clone())),
            Some(Err(e)) => Err(e),
            _ => match &k.child {
                None => s.next_storage_key(&k.at),
                Some(c) => s.next_child_storage_key(c, &k.at),
            },
        };
        match next {
            Ok(Some(n)) if n.starts_with(&k.prefix) => {
                k.at.clone_from(&n);
                Some(Ok(n))
            }
            Ok(_) => {
                k.complete = true;
                None
            }
            Err(e) => Some(Err(e)),
        }
    }
    fn next_pair(&mut self, s: &State<'a>) -> Option<Result<(Vec<u8>, Vec<u8>), String>> {
        let k = match self.next_key(s)? {
            Ok(k) => k,
            Err(e) => return Some(Err(e)),
        };
        let v = match &self.0.child {
            None => s.storage(&k),
            Some(c) => s.child_storage(c, &k),
        };
        Some(v.map(|v| (k, v.unwrap_or_default())))
    }
    fn was_complete(&self) -> bool {
        self.0.complete
    }
}

struct KeysOf<'a>(Keys, std::marker::PhantomData<&'a ()>);

impl<'a> Backend<BlakeTwo256> for State<'a> {
    type Error = String;
    type TrieBackendStorage = &'a Nodes;
    type RawIter = KeysOf<'a>;

    fn storage(&self, k: &[u8]) -> Result<Option<Vec<u8>>, String> {
        self.key(k).trie.storage(k)
    }
    fn storage_hash(&self, k: &[u8]) -> Result<Option<Hash>, String> {
        self.key(k).trie.storage_hash(k)
    }
    fn closest_merkle_value(&self, k: &[u8]) -> Result<Option<MerkleValue<Hash>>, String> {
        self.key(k).trie.closest_merkle_value(k)
    }
    fn child_closest_merkle_value(&self, c: &ChildInfo, k: &[u8]) -> Result<Option<MerkleValue<Hash>>, String> {
        self.child(c, k).trie.child_closest_merkle_value(c, k)
    }
    fn child_storage(&self, c: &ChildInfo, k: &[u8]) -> Result<Option<Vec<u8>>, String> {
        self.child(c, k).trie.child_storage(c, k)
    }
    fn child_storage_hash(&self, c: &ChildInfo, k: &[u8]) -> Result<Option<Hash>, String> {
        self.child(c, k).trie.child_storage_hash(c, k)
    }
    fn next_storage_key(&self, k: &[u8]) -> Result<Option<Vec<u8>>, String> {
        self.nodes.want(None, Some(k), true);
        self.trie.next_storage_key(k)
    }
    fn next_child_storage_key(&self, c: &ChildInfo, k: &[u8]) -> Result<Option<Vec<u8>>, String> {
        self.nodes.want(Some(c), Some(k), true);
        self.trie.next_child_storage_key(c, k)
    }
    fn storage_root<'b>(&self, delta: impl Iterator<Item = (&'b [u8], Option<&'b [u8]>)>, v: StateVersion) -> (Hash, BackendTransaction<BlakeTwo256>)
    where
        Hash: Ord,
    {
        let delta: Vec<_> = delta.collect();
        self.nodes.proof(&delta.iter().map(|(k, _)| k.to_vec()).collect::<Vec<_>>(), None);
        self.nodes.want(None, None, false);
        self.trie.storage_root(delta.into_iter(), v)
    }
    fn child_storage_root<'b>(
        &self,
        c: &ChildInfo,
        delta: impl Iterator<Item = (&'b [u8], Option<&'b [u8]>)>,
        v: StateVersion,
    ) -> (Hash, bool, BackendTransaction<BlakeTwo256>)
    where
        Hash: Ord,
    {
        let delta: Vec<_> = delta.collect();
        self.nodes.proof(&delta.iter().map(|(k, _)| k.to_vec()).collect::<Vec<_>>(), Some(c));
        self.nodes.want(Some(c), None, false);
        self.trie.child_storage_root(c, delta.into_iter(), v)
    }
    fn raw_iter(&self, a: IterArgs) -> Result<KeysOf<'a>, String> {
        let prefix = a.prefix.unwrap_or_default().to_vec();
        Ok(KeysOf(
            Keys {
                at: a.start_at.map_or_else(|| prefix.clone(), <[u8]>::to_vec),
                inclusive: !(a.start_at.is_some() && a.start_at_exclusive),
                prefix,
                child: a.child_info,
                complete: false,
            },
            std::marker::PhantomData,
        ))
    }
    fn register_overlay_stats(&self, _: &StateMachineStats) {}
    fn usage_info(&self) -> UsageInfo {
        UsageInfo::empty()
    }
}

/// The transaction with the runtime's metadata hash filled in, when it is one that signs that hash.
fn with_hash(x: &Transaction, hash: [u8; 32]) -> Option<Transaction> {
    use generic::Preamble::{Bare, General, Signed};
    let mut x = x.clone();
    let Transaction::Legacy(inner) = &mut x;
    let checks = match &mut inner.0.preamble {
        Signed(_, _, checks) | General(_, checks) => &mut checks.0,
        Bare(_) => return None,
    };
    (checks.2.encode() == [1]).then(|| checks.2 = frame_metadata_hash_extension::CheckMetadataHash::new_with_custom_hash(hash))?;
    Some(x)
}

/// The metadata hash of the chain's runtime. Some wallets sign it with a transaction. The chain's runtime holds it as a
/// constant that the build of the chain's own code puts in; this build has none. So it is looked up in the
/// chain's code: of the 32 bytes at each place there, the ones with which this runtime finds the signature right.
fn find_hash(x: &Transaction, nodes: &Nodes) -> Option<[u8; 32]> {
    let code = bytes(&nodes.question(json!({"values": [tohex(b":code")]}), None)[0])?;
    let code = sp_maybe_compressed_blob::decompress(&code, 64 << 20).ok()?;
    // A constant Option: the byte 1, then the hash, which like any hash holds few bytes twice.
    let mixed = |h: &[u8]| h.iter().collect::<BTreeSet<_>>().len() > 20;
    let places = code.windows(33).filter(|w| w[0] == 1 && mixed(&w[1..]));
    places.filter_map(|w| w[1..].try_into().ok()).find(|h| with_hash(x, *h).is_some_and(|x| x.check(&ChainContext::default()).is_ok()))
}

/// One transaction, as the runtime's executor applies it. When it signs the metadata hash, with the lines of the
/// executor itself (frame_executive, do_apply_extrinsic): that one writes and reads a transaction again, which would
/// drop the hash.
fn apply(x: Transaction, hash: &mut Option<[u8; 32]>, nodes: &Nodes) -> sp_runtime::ApplyExtrinsicResult {
    if with_hash(&x, [0; 32]).is_some() && hash.is_none() {
        *hash = find_hash(&x, nodes);
    }
    let Some(x) = hash.and_then(|h| with_hash(&x, h)) else { return Executive::apply_extrinsic(x) };
    let encoded = x.encode();
    let len = encoded.len();
    let x = x.check(&ChainContext::default())?;
    let info = x.get_dispatch_info();
    if !System::inherents_applied() {
        Executive::inherents_applied();
    }
    System::note_extrinsic(encoded);
    let r = x.apply::<Runtime>(&info, len)?;
    System::note_applied_extrinsic(&r, info);
    Ok(r.map(|_| ()).map_err(|e| e.error))
}

/// The blocks, one after the other, until the other side has no more. Exit 1 when one differs.
pub fn cmd_follow() {
    // Contracts and EVM calls run natively here and need more stack than a main thread has.
    let run = std::thread::Builder::new().stack_size(512 << 20).spawn(follow).expect("thread");
    match run.join() {
        Ok(0) => {}
        Ok(_) => std::process::exit(1),
        Err(_) => std::process::exit(3),
    }
}

fn follow() -> u64 {
    let nodes = Nodes::new(ask);
    let mut metadata_hash = None;
    let mut root: Option<Hash> = None;
    let mut off = 0;
    loop {
        let b = ask(json!({"block": true}));
        let Some(number) = b["number"].as_u64() else { return off };
        let t = Instant::now();
        let asked = nodes.asked.load(Ordering::Relaxed);
        let decode = |v: &Value| bytes(v).unwrap_or_default();
        let chain = generic::Header::<u32, BlakeTwo256>::decode(&mut &decode(&b["header"])[..]).expect("the header");
        let parent_root = Hash::from_slice(&decode(&b["parent_state_root"]));
        // From the second block on the run stands on its own state; it must be the chain's.
        let carried = root == Some(parent_root);
        let mut open = chain.clone();
        open.digest.logs.retain(|d| !matches!(d, DigestItem::Seal(..)));

        let state = State { nodes: &nodes, trie: TrieBackendBuilder::new(&nodes, parent_root).build() };
        let mut overlay = OverlayedChanges::<BlakeTwo256>::default();
        let xts = b["extrinsics"].as_array().cloned().unwrap_or_default();
        let (mut refused, mut failed) = (Vec::new(), 0u64);
        let ours = {
            let mut ext = Ext::new(&mut overlay, &state, None);
            sp_externalities::set_and_run_with_externalities(&mut ext, || {
                Executive::initialize_block(&open);
                for (i, x) in xts.iter().enumerate() {
                    match Transaction::decode(&mut &decode(x)[..]).inspect_err(|e| refused.push(format!("{i}: {e}"))) {
                        Err(_) => {}
                        Ok(x) => match apply(x, &mut metadata_hash, &nodes) {
                            Err(e) => refused.push(format!("{i}: {e:?}")),
                            Ok(Err(_)) => failed += 1,
                            Ok(Ok(())) => {}
                        },
                    }
                }
                Executive::finalize_block()
            })
        };
        let version = node_subtensor_runtime::VERSION.state_version();
        let made = overlay.drain_storage_changes(&state, version).expect("the storage changes");
        // Its new nodes stay, the ones that it replaced go (their hash stands at the end of the key).
        for (key, (node, count)) in made.transaction.clone().drain() {
            if count > 0 {
                nodes.add(node);
            } else if count < 0 {
                nodes.known.lock().unwrap().remove(&Hash::from_slice(&key[key.len() - 32..]));
            }
        }
        root = Some(made.transaction_storage_root);

        // The second look: every value written, against the node's value at this block.
        let children = made.child_storage_changes.iter().map(|(name, wrote)| (Some(ChildInfo::new_default(name)), wrote));
        let (mut written, mut differ) = (0, Vec::new());
        for (child, wrote) in std::iter::once((None, &made.main_storage_changes)).chain(children) {
            written += wrote.len();
            for part in wrote.chunks(1000) {
                let theirs = nodes.question(json!({"values": part.iter().map(|(k, _)| tohex(k)).collect::<Vec<_>>()}), child.as_ref());
                differ.extend(part.iter().enumerate().filter(|(i, (_, v))| bytes(&theirs[*i]) != *v).map(|(_, (k, _))| tohex(k)));
            }
        }
        let same = ours == open && differ.is_empty() && refused.is_empty();
        off += u64::from(!same);
        let r = ask(json!({"done": {
            "block": number,
            "same": same,
            "header": ours == open,
            "state_root": ours.state_root() == open.state_root(),
            "extrinsics": xts.len(),
            "extrinsics_failed": failed,
            "refused": refused,
            "values_written": written,
            "values_differ": differ.len(),
            "first_differ": differ.iter().take(20).collect::<Vec<_>>(),
            "child_tries_written": made.child_storage_changes.len(),
            "own_state": carried,
            "questions": nodes.asked.load(Ordering::Relaxed) - asked,
            "nodes_held": nodes.known.lock().unwrap().len(),
            "ms": t.elapsed().as_millis() as u64,
        }}));
        let _ = r;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use sp_state_machine::{InMemoryBackend, prove_child_read, prove_read};

    fn key(prefix: u8, i: u32) -> Vec<u8> {
        [&[prefix; 4][..], &sp_io::hashing::blake2_128(&i.to_le_bytes())].concat()
    }

    /// 600 keys under three prefixes, every third with a value of 100 bytes, and a contract with 60 keys.
    fn full_state(contract: &ChildInfo) -> InMemoryBackend<BlakeTwo256> {
        let value = |i: u32| Some(vec![i as u8; if i % 3 == 0 { 100 } else { 5 }]);
        let top = (0..600).map(|i| (key(1 + (i % 3) as u8, i), value(i))).collect::<Vec<_>>();
        let child = (0..60).map(|i| (key(9, i), value(i))).collect::<Vec<_>>();
        InMemoryBackend::<BlakeTwo256>::default().update(vec![(None, top), (Some(contract.clone()), child)], StateVersion::V1)
    }

    /// What a node answers from its full state.
    fn node(contract: ChildInfo) -> impl Fn(Value) -> Value + Send + Sync {
        move |q| {
            let state = full_state(&contract);
            let child = q.get("child").map(|_| &contract);
            if let Some(keys) = q["proof"].as_array() {
                let keys: Vec<Vec<u8>> = keys.iter().filter_map(bytes).collect();
                let proof = match child {
                    None => prove_read(state, &keys).unwrap(),
                    Some(c) => prove_child_read(state, c, &keys).unwrap(),
                };
                return proof.iter_nodes().map(|n| tohex(n)).collect();
            }
            let prefix = bytes(&q["first"]).unwrap();
            let mut at = bytes(&q["after"]).unwrap_or_else(|| prefix.clone());
            let read = |k: &[u8]| child.map_or_else(|| state.storage(k), |c| state.child_storage(c, k)).unwrap();
            if q["after"].is_null() && read(&at).is_some() {
                return json!(tohex(&at));
            }
            at = match child.map_or_else(|| state.next_storage_key(&at), |c| state.next_child_storage_key(c, &at)).unwrap() {
                Some(k) if k.starts_with(&prefix) => k,
                _ => return Value::Null,
            };
            json!(tohex(&at))
        }
    }

    /// Reads, walks, new keys, and removals that leave a branch with one child, in the state and in a contract.
    fn work(ext: &mut dyn sp_externalities::Externalities, contract: &ChildInfo) -> (Vec<Option<Vec<u8>>>, Vec<u8>) {
        let mut seen = vec![ext.storage(&key(1, 0)), ext.storage(&key(1, 1)), ext.next_storage_key(&key(2, 4)), ext.next_storage_key(&[3; 40])];
        seen.push(ext.child_storage(contract, &key(9, 3)));
        seen.push(ext.next_child_storage_key(contract, &key(9, 5)));
        for i in 0..600 {
            match i % 7 {
                0..=4 => ext.clear_storage(&key(1 + (i % 3) as u8, i)),
                5 => ext.set_storage(key(1 + (i % 3) as u8, i), vec![7; 40]),
                _ => {}
            }
        }
        (600..620).for_each(|i| ext.set_storage(key(2, i), vec![i as u8; 50]));
        drop(ext.clear_prefix(&[3; 4], None, None));
        (0..55).for_each(|i| ext.clear_child_storage(contract, &key(9, i)));
        ext.set_child_storage(contract, key(9, 99), vec![1; 60]);
        (seen, ext.storage_root(StateVersion::V1))
    }

    #[test]
    fn a_state_of_asked_for_nodes_gives_the_values_and_the_root_of_the_full_state() {
        let contract = ChildInfo::new_default(b"a contract");
        let full = full_state(&contract);
        let expected = work(&mut Ext::new(&mut OverlayedChanges::default(), &full, None), &contract);
        let nodes = Nodes::new(node(contract.clone()));
        let state = State { nodes: &nodes, trie: TrieBackendBuilder::new(&nodes, *full.root()).build() };
        assert_eq!(work(&mut Ext::new(&mut OverlayedChanges::default(), &state, None), &contract), expected);
    }

    #[test]
    fn a_read_asks_once_and_only_for_its_own_nodes() {
        let contract = ChildInfo::new_default(b"a contract");
        let full = full_state(&contract);
        let nodes = Nodes::new(node(contract));
        let state = State { nodes: &nodes, trie: TrieBackendBuilder::new(&nodes, *full.root()).build() };
        for _ in 0..3 {
            assert_eq!(state.storage(&key(1, 0)).unwrap(), Some(vec![0; 100]));
        }
        assert_eq!(nodes.asked.load(Ordering::Relaxed), 1);
        assert!(nodes.known.lock().unwrap().len() < 10);
        assert_eq!(state.storage(b"not there").unwrap(), None);
    }

    #[test]
    fn a_wrong_answer_is_an_error_and_never_a_value() {
        let contract = ChildInfo::new_default(b"a contract");
        let full = full_state(&contract);
        let nodes = Nodes::new(|q| if q["proof"].is_null() { Value::Null } else { json!([tohex(b"no node of this trie")]) });
        let state = State { nodes: &nodes, trie: TrieBackendBuilder::new(&nodes, *full.root()).build() };
        assert!(state.storage(&key(1, 0)).is_err());
    }
}
