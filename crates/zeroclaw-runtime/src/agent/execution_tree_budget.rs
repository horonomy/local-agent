use std::fmt;
use std::future::Future;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

use tokio::task_local;

use crate::agent::progress_ledger::ProgressLedger;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ExecutionTreeBudgetRole {
    Root,
    Child,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ExecutionTreeReservation {
    Iteration,
    FinalCompletion,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ExecutionTreeBudgetExhausted;

impl fmt::Display for ExecutionTreeBudgetExhausted {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("execution tree iteration budget exhausted")
    }
}

impl std::error::Error for ExecutionTreeBudgetExhausted {}

/// Whether this tree's spending is being made durable.
#[derive(Debug)]
enum Journal {
    /// No ledger was ever attached: the tree is in-memory only.
    Never,
    Attached(Arc<ProgressLedger>),
    /// A ledger was attached and its run has ended. Spending now would not be
    /// recorded, so it is refused until a ledger is attached again.
    Detached,
}

#[derive(Clone, Debug)]
pub struct ExecutionTreeBudget {
    remaining: Arc<AtomicUsize>,
    role: ExecutionTreeBudgetRole,
    /// The cap this tree was created with.
    limit: usize,
    /// The progress ledger that makes spending durable, shared by every clone
    /// and child of this tree.
    journal: Arc<Mutex<Journal>>,
}

/// Detaches a run's ledger from its budget when the run ends.
#[derive(Debug)]
pub struct LedgerAttachment {
    journal: Arc<Mutex<Journal>>,
}

impl Drop for LedgerAttachment {
    fn drop(&mut self) {
        *self.journal.lock().unwrap_or_else(|p| p.into_inner()) = Journal::Detached;
    }
}

task_local! {
    static ACTIVE_EXECUTION_TREE_BUDGET: Option<ExecutionTreeBudget>;
}

impl ExecutionTreeBudget {
    #[must_use]
    pub fn from_limit(limit: Option<usize>) -> Option<Self> {
        limit.filter(|&limit| limit > 0).map(Self::root)
    }

    #[must_use]
    pub fn root(limit: usize) -> Self {
        assert!(limit > 0, "execution tree budget must be positive");
        Self {
            remaining: Arc::new(AtomicUsize::new(limit)),
            role: ExecutionTreeBudgetRole::Root,
            limit,
            journal: Arc::new(Mutex::new(Journal::Never)),
        }
    }

    #[must_use]
    pub fn child(&self) -> Self {
        Self {
            remaining: Arc::clone(&self.remaining),
            role: ExecutionTreeBudgetRole::Child,
            limit: self.limit,
            journal: Arc::clone(&self.journal),
        }
    }

    /// Make this tree's spending durable in `ledger`, and take back what an
    /// earlier process of the same run already spent: a resumed run continues
    /// from the iterations it has left, it does not start again from the cap.
    ///
    /// A tree that is already journaled keeps its ledger (a nested run shares
    /// its parent's spending, it does not take it over) and `None` is returned.
    /// Otherwise the returned guard detaches the ledger when dropped, so the
    /// tree never keeps a finished run's ledger (and its lock) alive.
    ///
    /// Fails closed: if the ledger cannot record its cap, the tree is refused.
    pub fn attach_ledger(
        &self,
        ledger: Arc<ProgressLedger>,
    ) -> Result<Option<LedgerAttachment>, ExecutionTreeBudgetExhausted> {
        let mut journal = self.journal.lock().unwrap_or_else(|p| p.into_inner());
        if matches!(*journal, Journal::Attached(_)) {
            return Ok(None);
        }
        let allowed = ledger
            .bind_tree_limit(self.limit)
            .map_err(|_| ExecutionTreeBudgetExhausted)?;
        let left = allowed.saturating_sub(ledger.spent());
        self.remaining.fetch_min(left, Ordering::AcqRel);
        *journal = Journal::Attached(ledger);
        Ok(Some(LedgerAttachment {
            journal: Arc::clone(&self.journal),
        }))
    }

    #[must_use]
    pub fn role(&self) -> ExecutionTreeBudgetRole {
        self.role
    }

    #[must_use]
    pub fn remaining(&self) -> usize {
        self.remaining.load(Ordering::Acquire)
    }

    pub fn reserve(&self) -> Result<ExecutionTreeReservation, ExecutionTreeBudgetExhausted> {
        loop {
            let remaining = self.remaining.load(Ordering::Acquire);
            let reservation = match (self.role, remaining) {
                (_, 0) => return Err(ExecutionTreeBudgetExhausted),
                (ExecutionTreeBudgetRole::Child, 1) => {
                    return Err(ExecutionTreeBudgetExhausted);
                }
                (ExecutionTreeBudgetRole::Root, 1) => ExecutionTreeReservation::FinalCompletion,
                _ => ExecutionTreeReservation::Iteration,
            };
            if self
                .remaining
                .compare_exchange(
                    remaining,
                    remaining - 1,
                    Ordering::AcqRel,
                    Ordering::Acquire,
                )
                .is_ok()
            {
                // Durable before the work it pays for. A failed write is not
                // refunded: an unrecorded spend must never become free work.
                let journal = match &*self.journal.lock().unwrap_or_else(|p| p.into_inner()) {
                    Journal::Never => None,
                    Journal::Attached(ledger) => Some(Arc::clone(ledger)),
                    // The run that paid into a ledger is over: refuse rather
                    // than spend where nothing is recorded.
                    Journal::Detached => return Err(ExecutionTreeBudgetExhausted),
                };
                if let Some(ledger) = journal
                    && ledger.record_spend().is_err()
                {
                    return Err(ExecutionTreeBudgetExhausted);
                }
                return Ok(reservation);
            }
        }
    }

    #[must_use]
    pub fn current() -> Option<Self> {
        ACTIVE_EXECUTION_TREE_BUDGET
            .try_with(Clone::clone)
            .ok()
            .flatten()
    }

    pub async fn scope<F>(budget: Self, future: F) -> F::Output
    where
        F: Future,
    {
        Self::scope_optional(Some(budget), future).await
    }

    pub async fn scope_optional<F>(budget: Option<Self>, future: F) -> F::Output
    where
        F: Future,
    {
        // An uncapped independent turn must hide an enclosing caller's budget.
        ACTIVE_EXECUTION_TREE_BUDGET.scope(budget, future).await
    }
}

#[cfg(test)]
mod tests {
    use super::{
        ExecutionTreeBudget, ExecutionTreeBudgetExhausted, ExecutionTreeBudgetRole,
        ExecutionTreeReservation,
    };
    use std::sync::Arc;

    #[test]
    fn omitted_budget_is_disabled() {
        assert!(ExecutionTreeBudget::from_limit(None).is_none());
    }

    #[test]
    fn root_owns_the_final_slot() {
        let root = ExecutionTreeBudget::root(2);
        assert_eq!(root.reserve(), Ok(ExecutionTreeReservation::Iteration));
        assert_eq!(
            root.reserve(),
            Ok(ExecutionTreeReservation::FinalCompletion)
        );
        assert_eq!(root.reserve(), Err(ExecutionTreeBudgetExhausted));
        assert_eq!(root.remaining(), 0);
    }

    #[test]
    fn child_cannot_consume_the_final_slot_or_wrap() {
        let root = ExecutionTreeBudget::root(2);
        let child = root.child();
        assert_eq!(child.reserve(), Ok(ExecutionTreeReservation::Iteration));
        assert_eq!(child.reserve(), Err(ExecutionTreeBudgetExhausted));
        assert_eq!(root.remaining(), 1);
        assert_eq!(root.role(), ExecutionTreeBudgetRole::Root);
    }

    #[test]
    fn concurrent_children_leave_one_slot_for_root() {
        let root = Arc::new(ExecutionTreeBudget::root(32));
        let mut workers = Vec::new();
        for _ in 0..64 {
            let child = root.child();
            workers.push(std::thread::spawn(move || child.reserve().is_ok()));
        }
        let reservations = workers
            .into_iter()
            .filter_map(|worker| worker.join().ok())
            .filter(|reserved| *reserved)
            .count();
        assert_eq!(reservations, 31);
        assert_eq!(root.remaining(), 1);
        assert_eq!(
            root.reserve(),
            Ok(ExecutionTreeReservation::FinalCompletion)
        );
        assert_eq!(root.remaining(), 0);
    }

    #[tokio::test]
    async fn task_local_scope_is_awaited_but_not_detached() {
        let root = ExecutionTreeBudget::root(2);
        assert!(ExecutionTreeBudget::current().is_none());

        ExecutionTreeBudget::scope(root, async {
            assert_eq!(
                ExecutionTreeBudget::current().map(|budget| budget.role()),
                Some(ExecutionTreeBudgetRole::Root)
            );
            ExecutionTreeBudget::scope_optional(None, async {
                tokio::task::yield_now().await;
                assert!(ExecutionTreeBudget::current().is_none());
            })
            .await;
            assert_eq!(ExecutionTreeBudget::current().unwrap().remaining(), 2);
            let detached = ::zeroclaw_spawn::spawn!(async { ExecutionTreeBudget::current() })
                .await
                .expect("detached budget probe should join");
            assert!(detached.is_none());
        })
        .await;

        assert!(ExecutionTreeBudget::current().is_none());
    }

    // --- durable spending across a crash and resume ---------------------------

    fn resumed(
        path: &std::path::Path,
        limit: usize,
    ) -> (
        ExecutionTreeBudget,
        std::sync::Arc<super::ProgressLedger>,
        Option<super::LedgerAttachment>,
    ) {
        let ledger = std::sync::Arc::new(super::ProgressLedger::open(path, "prompt").unwrap());
        let budget = ExecutionTreeBudget::root(limit);
        // The caller holds the guard: while it lives the run is attached, and
        // dropping it ends the run and releases the ledger's lock.
        let guard = budget
            .attach_ledger(std::sync::Arc::clone(&ledger))
            .unwrap();
        (budget, ledger, guard)
    }

    #[test]
    fn a_resumed_run_continues_from_what_is_left_and_is_never_refunded() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        {
            let (budget, _ledger, _guard) = resumed(&path, 5);
            assert!(budget.reserve().is_ok());
            assert!(budget.reserve().is_ok());
            // The process dies here: the budget and the ledger handle are dropped.
        }
        let (budget, _ledger, _guard) = resumed(&path, 5);
        assert_eq!(budget.remaining(), 3);
        for _ in 0..3 {
            assert!(budget.reserve().is_ok());
        }
        assert_eq!(budget.reserve(), Err(ExecutionTreeBudgetExhausted));
        // A third process of the same run has nothing left either.
        drop(_guard);
        drop(budget);
        drop(_ledger);
        let (budget, _ledger, _guard) = resumed(&path, 5);
        assert_eq!(budget.remaining(), 0);
        assert_eq!(budget.reserve(), Err(ExecutionTreeBudgetExhausted));
    }

    #[test]
    fn a_larger_configured_limit_on_resume_buys_nothing() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        {
            let (budget, _ledger, _guard) = resumed(&path, 3);
            assert!(budget.reserve().is_ok());
            assert!(budget.reserve().is_ok());
        }
        let (budget, _ledger, _guard) = resumed(&path, 100);
        assert_eq!(budget.remaining(), 1);
    }

    #[test]
    fn a_spend_record_cut_short_by_a_kill_still_counts() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        {
            let (budget, _ledger, _guard) = resumed(&path, 4);
            assert!(budget.reserve().is_ok());
        }
        let mut text = std::fs::read_to_string(&path).unwrap();
        text.push_str("{\"spend"); // the kill landed mid-record
        std::fs::write(&path, text).unwrap();
        let (budget, _ledger, _guard) = resumed(&path, 4);
        assert_eq!(budget.remaining(), 2);
    }

    #[test]
    fn attaching_again_in_the_same_process_does_not_charge_twice() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        let ledger = std::sync::Arc::new(super::ProgressLedger::open(&path, "prompt").unwrap());
        let budget = ExecutionTreeBudget::root(5);
        let _guard = budget
            .attach_ledger(std::sync::Arc::clone(&ledger))
            .unwrap();
        assert!(budget.reserve().is_ok());
        // An already-journaled tree keeps its ledger and is not charged again.
        assert!(
            budget
                .attach_ledger(std::sync::Arc::clone(&ledger))
                .unwrap()
                .is_none()
        );
        assert_eq!(budget.remaining(), 4);
        assert_eq!(ledger.spent(), 1);
    }

    #[test]
    fn children_spend_into_the_same_ledger() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        let (budget, ledger, _guard) = resumed(&path, 6);
        let child = budget.child();
        assert!(child.reserve().is_ok());
        assert!(budget.reserve().is_ok());
        assert_eq!(ledger.spent(), 2);
    }

    #[test]
    fn a_finished_run_detaches_so_the_next_attempt_can_open_the_ledger() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        let budget = ExecutionTreeBudget::root(5);
        {
            let ledger = std::sync::Arc::new(super::ProgressLedger::open(&path, "prompt").unwrap());
            let guard = budget.attach_ledger(ledger).unwrap();
            assert!(budget.reserve().is_ok());
            drop(guard);
        }
        // The scheduler's budget outlives the attempt; a retry reopens the file.
        let ledger = std::sync::Arc::new(super::ProgressLedger::open(&path, "prompt").unwrap());
        let _guard = budget.attach_ledger(ledger).unwrap();
        assert_eq!(budget.remaining(), 4);
        assert!(budget.reserve().is_ok());
    }

    #[test]
    fn a_nested_run_does_not_take_over_its_parents_journal() {
        let dir = tempfile::TempDir::new().unwrap();
        let parent_ledger = std::sync::Arc::new(
            super::ProgressLedger::open(&dir.path().join("parent.ledger"), "p").unwrap(),
        );
        let nested_ledger = std::sync::Arc::new(
            super::ProgressLedger::open(&dir.path().join("nested.ledger"), "n").unwrap(),
        );
        let budget = ExecutionTreeBudget::root(5);
        let _parent = budget
            .attach_ledger(std::sync::Arc::clone(&parent_ledger))
            .unwrap();
        assert!(
            budget
                .child()
                .attach_ledger(std::sync::Arc::clone(&nested_ledger))
                .unwrap()
                .is_none()
        );
        assert!(budget.child().reserve().is_ok());
        assert_eq!(parent_ledger.spent(), 1);
        assert_eq!(nested_ledger.spent(), 0);
    }

    #[test]
    fn spending_after_the_ledger_detached_is_refused_not_lost() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        let ledger = std::sync::Arc::new(super::ProgressLedger::open(&path, "prompt").unwrap());
        let budget = ExecutionTreeBudget::root(5);
        let child = budget.child();
        let guard = budget
            .attach_ledger(std::sync::Arc::clone(&ledger))
            .unwrap();
        assert!(child.reserve().is_ok());
        drop(guard);
        // A straggler (a detached worker) must not spend where nothing records it.
        assert_eq!(child.reserve(), Err(ExecutionTreeBudgetExhausted));
        assert_eq!(ledger.spent(), 1);
    }
}
