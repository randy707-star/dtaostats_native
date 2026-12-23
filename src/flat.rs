//! The store of a forecast: the chain's storage as one flat map in memory.
//!
//! Every storage call of the runtime ends in an `Externalities` object. Substrate's own one for tests
//! (`TestExternalities`) keeps a set of changes in key order above a trie, so that it can give a
//! storage root. A forecast never asks for a root, and most of its time went into that store. This one
//! keeps the values in a hash map, the keys once more in order for the walks over a prefix, and what it
//! takes to undo the open storage transactions. The runtime's code runs on it unchanged. `run --store
//! trie` steps the same blocks on Substrate's store: both leave the same state, key by key.

use codec::{Compact, CompactLen, Decode, Encode};
use sp_core::storage::{ChildInfo, StateVersion, TrackedStorageKey, well_known_keys::CODE};
use sp_externalities::{Error, Extension, ExtensionStore, Extensions, Externalities, MultiRemovalResults};
use std::any::{Any, TypeId};
use std::collections::{BTreeSet, HashMap};
use std::hash::{BuildHasherDefault, Hasher};
use std::ops::Bound;

/// A storage key starts with 32 bytes that are hashes already: a cheap mix of its words is enough.
#[derive(Default)]
struct KeyHasher(u64);

impl Hasher for KeyHasher {
    fn write(&mut self, bytes: &[u8]) {
        for part in bytes.chunks(8) {
            let mut word = [0u8; 8];
            word[..part.len()].copy_from_slice(part);
            self.0 = (self.0.rotate_left(5) ^ u64::from_le_bytes(word)).wrapping_mul(0x9e37_79b9_7f4a_7c15);
        }
    }
    fn finish(&self) -> u64 {
        self.0 ^ (self.0 >> 32)
    }
}

/// How to take back one write of an open transaction.
enum Undo {
    /// The key held this value (None: it was not there).
    Value(Vec<u8>, Option<Vec<u8>>),
    /// The key held a list of so many items, in so many bytes after its count.
    Append(Vec<u8>, u32, usize),
}

#[derive(Default)]
pub struct Flat {
    values: HashMap<Vec<u8>, Vec<u8>, BuildHasherDefault<KeyHasher>>,
    order: BTreeSet<Vec<u8>>,
    undo: Vec<Undo>,
    /// The length of `undo` at the start of each open transaction.
    open: Vec<usize>,
    extensions: Extensions,
}

/// The number of items of an encoded list, and the bytes that this number takes.
fn count(list: &[u8]) -> (u32, usize) {
    let n = Compact::<u32>::decode(&mut &list[..]).expect("an encoded list starts with its count").0;
    (n, Compact::<u32>::compact_len(&n))
}

fn set_count(list: &mut Vec<u8>, n: u32) {
    let head = count(list).1;
    list.splice(..head, Compact(n).encode());
}

impl Flat {
    /// A store that holds these entries and, as `TestExternalities` does, an empty `:code`.
    pub fn new<'a>(entries: impl Iterator<Item = (&'a Vec<u8>, &'a Vec<u8>)>) -> Self {
        let mut s = Self::default();
        s.put(CODE.to_vec(), Some(Vec::new()));
        for (k, v) in entries {
            s.put(k.clone(), Some(v.clone()));
        }
        s
    }

    pub fn execute_with<R>(&mut self, f: impl FnOnce() -> R) -> R {
        sp_externalities::set_and_run_with_externalities(self, f)
    }

    fn put(&mut self, key: Vec<u8>, value: Option<Vec<u8>>) {
        let old = match value {
            None => {
                let old = self.values.remove(&key);
                if old.is_some() {
                    self.order.remove(&key);
                }
                old
            }
            Some(new) => match self.values.get_mut(&key) {
                Some(v) => Some(std::mem::replace(v, new)),
                None => {
                    self.order.insert(key.clone());
                    self.values.insert(key.clone(), new)
                }
            },
        };
        if !self.open.is_empty() {
            self.undo.push(Undo::Value(key, old));
        }
    }
}

impl Externalities for Flat {
    fn storage(&mut self, key: &[u8]) -> Option<Vec<u8>> {
        self.values.get(key).cloned()
    }

    fn exists_storage(&mut self, key: &[u8]) -> bool {
        self.values.contains_key(key)
    }

    fn storage_hash(&mut self, key: &[u8]) -> Option<Vec<u8>> {
        self.values.get(key).map(|v| sp_core::blake2_256(v).to_vec())
    }

    fn place_storage(&mut self, key: Vec<u8>, value: Option<Vec<u8>>) {
        self.put(key, value)
    }

    fn storage_append(&mut self, key: Vec<u8>, item: Vec<u8>) {
        let Some(list) = self.values.get_mut(&key) else {
            return self.put(key, Some([Compact(1u32).encode(), item].concat()));
        };
        let (n, head) = count(list);
        if !self.open.is_empty() {
            self.undo.push(Undo::Append(key, n, list.len() - head));
        }
        set_count(list, n + 1);
        list.extend(item);
    }

    fn next_storage_key(&mut self, key: &[u8]) -> Option<Vec<u8>> {
        self.order.range::<[u8], _>((Bound::Excluded(key), Bound::Unbounded)).next().cloned()
    }

    /// Everything under the prefix goes, whatever the limit: Substrate's limit counts the keys of its
    /// trie, and in its store too a forecast held every key in the set of changes above that.
    fn clear_prefix(&mut self, prefix: &[u8], _limit: Option<u32>, _cursor: Option<&[u8]>) -> MultiRemovalResults {
        let from = (Bound::Included(prefix), Bound::Unbounded);
        let keys: Vec<Vec<u8>> = self.order.range::<[u8], _>(from).take_while(|k| k.starts_with(prefix)).cloned().collect();
        let unique = keys.len() as u32;
        for k in keys {
            self.put(k, None);
        }
        MultiRemovalResults { maybe_cursor: None, backend: 0, unique, loops: 0 }
    }

    fn storage_start_transaction(&mut self) {
        self.open.push(self.undo.len());
    }

    fn storage_commit_transaction(&mut self) -> Result<(), ()> {
        self.open.pop().ok_or(())?;
        if self.open.is_empty() {
            self.undo.clear();
        }
        Ok(())
    }

    fn storage_rollback_transaction(&mut self) -> Result<(), ()> {
        let start = self.open.pop().ok_or(())?;
        let outer = std::mem::take(&mut self.open); // what is taken back is not written down again
        while self.undo.len() > start {
            match self.undo.pop() {
                Some(Undo::Value(key, old)) => self.put(key, old),
                Some(Undo::Append(key, n, bytes)) => {
                    let list = self.values.get_mut(&key).expect("the list appended to is there");
                    set_count(list, n);
                    list.truncate(count(list).1 + bytes);
                }
                None => break,
            }
        }
        self.open = outer;
        Ok(())
    }

    // What no code of a block hook calls: child tries, roots, indexed transactions, benchmarks.
    fn set_offchain_storage(&mut self, _key: &[u8], _value: Option<&[u8]>) {}
    fn child_storage_hash(&mut self, _: &ChildInfo, _: &[u8]) -> Option<Vec<u8>> {
        unsupported()
    }
    fn child_storage(&mut self, _: &ChildInfo, _: &[u8]) -> Option<Vec<u8>> {
        unsupported()
    }
    fn next_child_storage_key(&mut self, _: &ChildInfo, _: &[u8]) -> Option<Vec<u8>> {
        unsupported()
    }
    fn kill_child_storage(&mut self, _: &ChildInfo, _: Option<u32>, _: Option<&[u8]>) -> MultiRemovalResults {
        unsupported()
    }
    fn clear_child_prefix(&mut self, _: &ChildInfo, _: &[u8], _: Option<u32>, _: Option<&[u8]>) -> MultiRemovalResults {
        unsupported()
    }
    fn place_child_storage(&mut self, _: &ChildInfo, _: Vec<u8>, _: Option<Vec<u8>>) {
        unsupported()
    }
    fn storage_root(&mut self, _: StateVersion) -> Vec<u8> {
        unsupported()
    }
    fn child_storage_root(&mut self, _: &ChildInfo, _: StateVersion) -> Vec<u8> {
        unsupported()
    }
    fn wipe(&mut self) {
        unsupported()
    }
    fn commit(&mut self) {
        unsupported()
    }
    fn read_write_count(&self) -> (u32, u32, u32, u32) {
        unsupported()
    }
    fn reset_read_write_count(&mut self) {
        unsupported()
    }
    fn get_whitelist(&self) -> Vec<TrackedStorageKey> {
        unsupported()
    }
    fn set_whitelist(&mut self, _: Vec<TrackedStorageKey>) {
        unsupported()
    }
    fn get_read_and_written_keys(&self) -> Vec<(Vec<u8>, u32, u32, bool)> {
        unsupported()
    }
}

fn unsupported() -> ! {
    panic!("the flat store has no child tries, storage roots or benchmark counts")
}

impl ExtensionStore for Flat {
    fn extension_by_type_id(&mut self, id: TypeId) -> Option<&mut dyn Any> {
        self.extensions.get_mut(id)
    }
    fn register_extension_with_type_id(&mut self, id: TypeId, extension: Box<dyn Extension>) -> Result<(), Error> {
        self.extensions.register_with_type_id(id, extension)
    }
    fn deregister_extension_by_type_id(&mut self, id: TypeId) -> Result<(), Error> {
        if self.extensions.deregister(id) { Ok(()) } else { Err(Error::ExtensionIsNotRegistered(id)) }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The same calls, in a fixed random order, on this store and on Substrate's: every answer and every
    /// state in between must be the same.
    #[test]
    fn it_answers_as_substrates_store() {
        let key = |r: u32| -> Vec<u8> { [vec![b'p', (r % 3) as u8], vec![(r / 3 % 7) as u8; 1 + (r / 21 % 2) as usize]].concat() };
        let all = || {
            let (mut k, mut out) = (Vec::new(), Vec::new());
            while let Some(n) = sp_io::storage::next_key(&k) {
                out.push((n.clone(), sp_io::storage::get(&n).expect("a listed key has a value").to_vec()));
                k = n;
            }
            out
        };
        let run = || {
            let (mut x, mut depth, mut seen) = (88172645463325252u64, 0u32, Vec::new());
            for step in 0..20_000u32 {
                x ^= x << 13;
                x ^= x >> 7;
                x ^= x << 17;
                let (what, r) = ((x % 30) as u32, (x >> 20) as u32);
                match what {
                    0..=6 => sp_io::storage::set(&key(r), &x.to_le_bytes()[..(r % 9) as usize]),
                    7..=8 => sp_io::storage::clear(&key(r)),
                    9..=13 => sp_io::storage::append(&[b'l', (r % 2) as u8], vec![r as u8; 1 + (r % 5) as usize]),
                    14 => sp_io::storage::clear(&[b'l', (r % 2) as u8]),
                    15 => {
                        let gone = match sp_io::storage::clear_prefix(&key(r)[..1 + (r % 2) as usize], None) {
                            sp_io::KillStorageResult::AllRemoved(n) => (n, "all"),
                            sp_io::KillStorageResult::SomeRemaining(n) => (n, "some"),
                        };
                        seen.push((step, format!("{gone:?}")));
                    }
                    16 | 17 if depth < 5 => {
                        sp_io::storage::start_transaction();
                        depth += 1;
                    }
                    18 if depth > 0 => {
                        sp_io::storage::commit_transaction();
                        depth -= 1;
                    }
                    19 if depth > 0 => {
                        sp_io::storage::rollback_transaction();
                        depth -= 1;
                    }
                    _ => seen.push((step, format!("{:?} {}", sp_io::storage::get(&key(r)), sp_io::storage::exists(&key(r))))),
                }
                if step % 50 == 0 {
                    seen.push((step, format!("{:?}", all())));
                }
            }
            while depth > 0 {
                sp_io::storage::rollback_transaction();
                depth -= 1;
            }
            seen.push((u32::MAX, format!("{:?}", all())));
            seen
        };
        let theirs = sp_io::TestExternalities::new(Default::default()).execute_with(run);
        let ours = Flat::new(std::iter::empty()).execute_with(run);
        assert!(theirs.len() > 5_000, "only {} answers compared", theirs.len());
        for (a, b) in theirs.iter().zip(&ours) {
            assert_eq!(a, b);
        }
        assert_eq!(theirs.len(), ours.len());
    }
}
