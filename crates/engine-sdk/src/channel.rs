//! Small bounded multi-producer/multi-consumer channel built on `Mutex` + `Condvar`.
//!
//! The protocol requires bounded channels (docs/protocol.md §۵): `in_tx` and `out_tx`
//! capacity 256, `control_tx` capacity 16. No third-party dependency is needed.

use std::collections::VecDeque;
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

struct Inner<T> {
    queue: VecDeque<T>,
    capacity: usize,
    closed: bool,
}

struct Shared<T> {
    inner: Mutex<Inner<T>>,
    not_empty: Condvar,
    not_full: Condvar,
}

/// Cloneable sender half.
pub struct Sender<T> {
    shared: Arc<Shared<T>>,
}

/// Single/logical receiver half.
pub struct Receiver<T> {
    shared: Arc<Shared<T>>,
}

/// Error returned when the channel is disconnected.
#[derive(Debug, PartialEq, Eq)]
pub struct SendError<T>(pub T);

/// Error returned by [`Sender::send_timeout`].
#[derive(Debug, PartialEq, Eq)]
pub enum SendTimeoutError<T> {
    Timeout(T),
    Disconnected(T),
}

/// Error returned by [`Receiver::recv_timeout`].
#[derive(Debug, PartialEq, Eq)]
pub enum RecvTimeoutError {
    Timeout,
    Disconnected,
}

/// Error returned by [`Receiver::recv`].
#[derive(Debug, PartialEq, Eq)]
pub struct RecvError;

/// Create a bounded channel with the given capacity (>= 1).
pub fn bounded<T>(capacity: usize) -> (Sender<T>, Receiver<T>) {
    let capacity = capacity.max(1);
    let shared = Arc::new(Shared {
        inner: Mutex::new(Inner {
            queue: VecDeque::with_capacity(capacity),
            capacity,
            closed: false,
        }),
        not_empty: Condvar::new(),
        not_full: Condvar::new(),
    });
    (
        Sender {
            shared: Arc::clone(&shared),
        },
        Receiver { shared },
    )
}

impl<T> Clone for Sender<T> {
    fn clone(&self) -> Self {
        Self {
            shared: Arc::clone(&self.shared),
        }
    }
}

impl<T> Sender<T> {
    pub fn capacity(&self) -> usize {
        self.shared
            .inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .capacity
    }

    /// Blocking send. Waits until space is available or the receiver is dropped.
    pub fn send(&self, item: T) -> Result<(), SendError<T>> {
        let mut guard = self.shared.inner.lock().unwrap_or_else(|e| e.into_inner());
        loop {
            if guard.closed {
                return Err(SendError(item));
            }
            if guard.queue.len() < guard.capacity {
                guard.queue.push_back(item);
                self.shared.not_empty.notify_one();
                return Ok(());
            }
            guard = self
                .shared
                .not_full
                .wait(guard)
                .unwrap_or_else(|e| e.into_inner());
        }
    }

    /// Send with a deadline. Returns `Timeout(item)` when the channel stayed full for `timeout`.
    pub fn send_timeout(&self, item: T, timeout: Duration) -> Result<(), SendTimeoutError<T>> {
        let deadline = Instant::now() + timeout;
        let mut guard = self.shared.inner.lock().unwrap_or_else(|e| e.into_inner());
        loop {
            if guard.closed {
                return Err(SendTimeoutError::Disconnected(item));
            }
            if guard.queue.len() < guard.capacity {
                guard.queue.push_back(item);
                self.shared.not_empty.notify_one();
                return Ok(());
            }
            let now = Instant::now();
            if now >= deadline {
                return Err(SendTimeoutError::Timeout(item));
            }
            let (g, _) = self
                .shared
                .not_full
                .wait_timeout(guard, deadline - now)
                .unwrap_or_else(|e| e.into_inner());
            guard = g;
        }
    }

    /// Non-blocking send.
    pub fn try_send(&self, item: T) -> Result<(), SendTimeoutError<T>> {
        let mut guard = self.shared.inner.lock().unwrap_or_else(|e| e.into_inner());
        if guard.closed {
            return Err(SendTimeoutError::Disconnected(item));
        }
        if guard.queue.len() < guard.capacity {
            guard.queue.push_back(item);
            self.shared.not_empty.notify_one();
            Ok(())
        } else {
            Err(SendTimeoutError::Timeout(item))
        }
    }
}

impl<T> Receiver<T> {
    pub fn capacity(&self) -> usize {
        self.shared
            .inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .capacity
    }

    /// Blocking receive.
    pub fn recv(&self) -> Result<T, RecvError> {
        let mut guard = self.shared.inner.lock().unwrap_or_else(|e| e.into_inner());
        loop {
            if let Some(item) = guard.queue.pop_front() {
                self.shared.not_full.notify_one();
                return Ok(item);
            }
            if guard.closed {
                return Err(RecvError);
            }
            guard = self
                .shared
                .not_empty
                .wait(guard)
                .unwrap_or_else(|e| e.into_inner());
        }
    }

    /// Receive with a timeout.
    pub fn recv_timeout(&self, timeout: Duration) -> Result<T, RecvTimeoutError> {
        let deadline = Instant::now() + timeout;
        let mut guard = self.shared.inner.lock().unwrap_or_else(|e| e.into_inner());
        loop {
            if let Some(item) = guard.queue.pop_front() {
                self.shared.not_full.notify_one();
                return Ok(item);
            }
            if guard.closed {
                return Err(RecvTimeoutError::Disconnected);
            }
            let now = Instant::now();
            if now >= deadline {
                return Err(RecvTimeoutError::Timeout);
            }
            let (g, _) = self
                .shared
                .not_empty
                .wait_timeout(guard, deadline - now)
                .unwrap_or_else(|e| e.into_inner());
            guard = g;
        }
    }

    /// Non-blocking receive.
    pub fn try_recv(&self) -> Result<T, RecvTimeoutError> {
        let mut guard = self.shared.inner.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(item) = guard.queue.pop_front() {
            self.shared.not_full.notify_one();
            Ok(item)
        } else if guard.closed {
            Err(RecvTimeoutError::Disconnected)
        } else {
            Err(RecvTimeoutError::Timeout)
        }
    }

    /// Number of queued items.
    pub fn len(&self) -> usize {
        self.shared
            .inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .queue
            .len()
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

impl<T> Drop for Receiver<T> {
    fn drop(&mut self) {
        let mut guard = self.shared.inner.lock().unwrap_or_else(|e| e.into_inner());
        guard.closed = true;
        self.shared.not_empty.notify_all();
        self.shared.not_full.notify_all();
    }
}

impl<T> Drop for Sender<T> {
    fn drop(&mut self) {
        // When the last sender is dropped, wake receivers so they can observe disconnection.
        if Arc::strong_count(&self.shared) == 2 {
            let mut guard = self.shared.inner.lock().unwrap_or_else(|e| e.into_inner());
            guard.closed = true;
            self.shared.not_empty.notify_all();
            self.shared.not_full.notify_all();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::thread;

    #[test]
    fn blocking_send_applies_backpressure() {
        let (tx, rx) = bounded::<u32>(2);
        tx.send(1).unwrap();
        tx.send(2).unwrap();
        assert_eq!(rx.len(), 2);
        let t = thread::spawn(move || {
            tx.send(3).unwrap();
        });
        thread::sleep(Duration::from_millis(50));
        assert_eq!(rx.recv().unwrap(), 1);
        t.join().unwrap();
        assert_eq!(rx.recv().unwrap(), 2);
        assert_eq!(rx.recv().unwrap(), 3);
    }

    #[test]
    fn send_timeout_reports_timeout_and_keeps_item() {
        let (tx, rx) = bounded::<u32>(1);
        tx.send(1).unwrap();
        let err = tx.send_timeout(2, Duration::from_millis(30)).unwrap_err();
        assert_eq!(err, SendTimeoutError::Timeout(2));
        assert_eq!(rx.recv().unwrap(), 1);
        tx.send_timeout(2, Duration::from_millis(30)).unwrap();
        assert_eq!(rx.recv().unwrap(), 2);
    }

    #[test]
    fn recv_timeout_works() {
        let (tx, rx) = bounded::<u32>(1);
        assert_eq!(
            rx.recv_timeout(Duration::from_millis(20)),
            Err(RecvTimeoutError::Timeout)
        );
        tx.send(5).unwrap();
        assert_eq!(rx.recv_timeout(Duration::from_millis(20)), Ok(5));
    }

    #[test]
    fn disconnect_wakes_blocked_receiver() {
        let (tx, rx) = bounded::<u32>(1);
        let t = thread::spawn(move || {
            thread::sleep(Duration::from_millis(30));
            drop(tx);
        });
        assert_eq!(rx.recv(), Err(RecvError));
        t.join().unwrap();
    }

    #[test]
    fn disconnect_wakes_blocked_sender() {
        let (tx, rx) = bounded::<u32>(1);
        tx.send(1).unwrap();
        let t = thread::spawn(move || {
            thread::sleep(Duration::from_millis(30));
            drop(rx);
        });
        assert_eq!(tx.send(2), Err(SendError(2)));
        t.join().unwrap();
    }
}
