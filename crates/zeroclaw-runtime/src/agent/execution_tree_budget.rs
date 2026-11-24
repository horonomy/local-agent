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

#[derive(Clone, Debug)]
pub struct ExecutionTreeBudget {
    remaining: Arc<AtomicUsize>,
    role: ExecutionTreeBudgetRole,
    /// The cap this tree was created with.
    limit: usize,
    /// The progress ledger that makes spending durable, shared by every clone
    /// and child of this tree.
    journal: Arc<Mutex<Option<Arc<ProgressLedger>>>>,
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
            journal: Arc::new(Mutex::new(None)),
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
    /// Fails closed: if the ledger cannot record its cap, the tree is refused.
    pub fn attach_ledger(
        &self,
        ledger: Arc<ProgressLedger>,
    ) -> Result<(), ExecutionTreeBudgetExhausted> {
        let allowed = ledger
            .bind_tree_limit(self.limit)
            .map_err(|_| ExecutionTreeBudgetExhausted)?;
        let left = allowed.saturating_sub(ledger.spent());
        self.remaining.fetch_min(left, Ordering::AcqRel);
        *self.journal.lock().unwrap_or_else(|p| p.into_inner()) = Some(ledger);
        Ok(())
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
                let journal = self
                    .journal
                    .lock()
                    .unwrap_or_else(|p| p.into_inner())
                    .clone();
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
    ) -> (ExecutionTreeBudget, std::sync::Arc<super::ProgressLedger>) {
        let ledger = std::sync::Arc::new(super::ProgressLedger::open(path, "prompt").unwrap());
        let budget = ExecutionTreeBudget::root(limit);
        budget
            .attach_ledger(std::sync::Arc::clone(&ledger))
            .unwrap();
        (budget, ledger)
    }

    #[test]
    fn a_resumed_run_continues_from_what_is_left_and_is_never_refunded() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        {
            let (budget, _ledger) = resumed(&path, 5);
            assert!(budget.reserve().is_ok());
            assert!(budget.reserve().is_ok());
            // The process dies here: the budget and the ledger handle are dropped.
        }
        let (budget, _ledger) = resumed(&path, 5);
        assert_eq!(budget.remaining(), 3);
        for _ in 0..3 {
            assert!(budget.reserve().is_ok());
        }
        assert_eq!(budget.reserve(), Err(ExecutionTreeBudgetExhausted));
        // A third process of the same run has nothing left either.
        drop(budget);
        drop(_ledger);
        let (budget, _ledger) = resumed(&path, 5);
        assert_eq!(budget.remaining(), 0);
        assert_eq!(budget.reserve(), Err(ExecutionTreeBudgetExhausted));
    }

    #[test]
    fn a_larger_configured_limit_on_resume_buys_nothing() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        {
            let (budget, _ledger) = resumed(&path, 3);
            assert!(budget.reserve().is_ok());
            assert!(budget.reserve().is_ok());
        }
        let (budget, _ledger) = resumed(&path, 100);
        assert_eq!(budget.remaining(), 1);
    }

    #[test]
    fn a_spend_record_cut_short_by_a_kill_still_counts() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        {
            let (budget, _ledger) = resumed(&path, 4);
            assert!(budget.reserve().is_ok());
        }
        let mut text = std::fs::read_to_string(&path).unwrap();
        text.push_str("{\"spend"); // the kill landed mid-record
        std::fs::write(&path, text).unwrap();
        let (budget, _ledger) = resumed(&path, 4);
        assert_eq!(budget.remaining(), 2);
    }

    #[test]
    fn attaching_again_in_the_same_process_does_not_charge_twice() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        let ledger = std::sync::Arc::new(super::ProgressLedger::open(&path, "prompt").unwrap());
        let budget = ExecutionTreeBudget::root(5);
        budget
            .attach_ledger(std::sync::Arc::clone(&ledger))
            .unwrap();
        assert!(budget.reserve().is_ok());
        budget
            .attach_ledger(std::sync::Arc::clone(&ledger))
            .unwrap();
        assert_eq!(budget.remaining(), 4);
        assert_eq!(ledger.spent(), 1);
    }

    #[test]
    fn children_spend_into_the_same_ledger() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        let (budget, ledger) = resumed(&path, 6);
        let child = budget.child();
        assert!(child.reserve().is_ok());
        assert!(budget.reserve().is_ok());
        assert_eq!(ledger.spent(), 2);
    }
}
