use super::*;

fn head(request: u32, kind: &str, seq: u32, data: Value) -> Header {
    Header {
        version: 1,
        generation: "run".into(),
        request,
        operation: "preview".into(),
        kind: kind.into(),
        seq,
        data,
        size: 0,
    }
}

fn request(id: &str) -> Header {
    head(0, "request", 0, json!({"args":{"id":id},"bytes":0}))
}

#[test]
fn rejects_stale_generation_truncation_and_declared_oversize() {
    let h = head(1, "chunk", 0, json!({}));
    let raw = h.encode(&[]).unwrap();
    assert!(Header::read(&mut &raw[..], "other").is_err());
    for end in 0..raw.len() {
        assert!(Header::read(&mut &raw[..end], "run").is_err());
    }
    let mut bad = h;
    bad.size = (MAX_BLOCK + 1) as u32;
    let mut bytes = bad.encode(&[]).unwrap();
    bytes.push(1);
    let mut input = &bytes[..];
    assert!(Header::read(&mut input, "run").is_err());
    assert_eq!(input, &[1]); // 校验失败不读取负载。
}

#[test]
fn dropped_channel_does_not_break_other_requests() {
    let pipes = Arc::new(Pipes::default());
    let channel = Channel::new(|_| Err(tauri::Error::AssetNotFound("closed".into())));
    let (mut first, mut second) = {
        let mut router = pipes.router.lock().unwrap();
        (
            router.start(request("a"), &[], Some(channel)).unwrap(),
            router.start(request("b"), &[], None).unwrap(),
        )
    };
    let mut frames = Vec::new();
    for n in 0..2 {
        frames.extend(
            head(1, "progress", n, json!({"value":"partial"}))
                .encode(&[])
                .unwrap(),
        );
    }
    for (id, seq) in [(2, 0), (1, 2)] {
        let mut data = head(id, "chunk", seq, json!({}));
        data.size = 4;
        frames.extend(data.encode(b"null").unwrap());
        frames.extend(
            head(id, "success", seq + 1, json!({"bytes":4,"format":"json"}))
                .encode(&[])
                .unwrap(),
        );
    }
    assert_eq!(
        pipes.read(&frames[..], "run", SandboxVault::default()),
        Err(OFFLINE)
    ); // 读到测试流末尾
    for answer in [&mut first, &mut second] {
        assert_eq!(answer.try_recv().unwrap().unwrap(), b"null");
    }
}

#[test]
fn cancel_before_or_during_upload() {
    let mut r = Router::default();
    let mut first = r
        .start(request("a"), &vec![1; MAX_BLOCK + 1], None)
        .unwrap();
    let mut second = r.start(request("b"), &[2; 20], None).unwrap();
    assert_eq!(r.chunks.len(), 3);
    let (id, _) = r.control.pop_front().unwrap();
    assert_eq!(id, 1);
    r.cancel("run", Cancel::Preview("b")).unwrap();
    assert_eq!(second.try_recv().unwrap(), Err(CANCELLED));
    assert!(r.control.is_empty());
    assert_eq!(r.chunks.len(), 2);
    let (_, block) = r.chunks.pop_front().unwrap();
    let (chunk, bytes) = Header::read(&mut &block[..], "run").unwrap();
    assert_eq!((chunk.seq, bytes.len()), (1, MAX_BLOCK));
    r.cancel("run", Cancel::Clear).unwrap();
    r.cancel("run", Cancel::Clear).unwrap();
    assert!(r.chunks.is_empty());
    assert_eq!(r.control.len(), 1);
    let (_, cancel) = r.control.pop_front().unwrap();
    assert_eq!(
        Header::read(&mut &cancel[..], "run").unwrap().0.kind,
        "cancel"
    );
    let late = head(1, "progress", 0, json!({"value":"too late"}));
    assert!(r.route(late, vec![]).unwrap().is_none());
    r.route(head(1, "error", 1, json!({"code":"internal"})), vec![])
        .unwrap();
    assert_eq!(first.try_recv().unwrap(), Err(CANCELLED));
}

#[test]
fn cancellation_is_scoped_to_the_owning_operation() {
    let mut r = Router::default();
    let mut responses = vec![];
    for (op, id) in [
        ("preview", "a"),
        ("process", "a"),
        ("process", "b"),
        ("configure", "a"),
        ("snapshot", "a"),
        ("confirm_preview", "a"),
        ("remove", "a"),
        ("add", "a"),
    ] {
        let mut h = request(id);
        h.operation = op.into();
        responses.push(r.start(h, &[], None).unwrap());
    }
    r.cancel("run", Cancel::Message("a")).unwrap();
    assert_eq!(responses[1].try_recv().unwrap(), Err(CANCELLED));
    assert_eq!(r.waiting.len(), 7);
    r.cancel("run", Cancel::Preview("a")).unwrap();
    assert_eq!(responses[0].try_recv().unwrap(), Err(CANCELLED));
    assert_eq!(r.waiting.len(), 6);
    r.cancel("run", Cancel::Clear).unwrap();
    assert_eq!(responses[2].try_recv().unwrap(), Err(CANCELLED));
    assert_eq!(r.waiting.len(), 5);
    assert_eq!(r.control.len(), 5);
}

#[test]
fn rejects_wrong_sequence_size_duplicate_terminal_and_wrong_format() {
    for (seq, bytes, format) in [
        (2, 4, "json"),
        (1, 5, "json"),
        (1, 4, "wav"),
        (1, 4, "json"),
    ] {
        let mut r = Router::default();
        let mut done = r.start(request("a"), &[], None).unwrap();
        r.control.pop_front();
        r.route(head(1, "chunk", 0, json!({})), b"null".to_vec())
            .unwrap();
        let success = || head(1, "success", seq, json!({"bytes":bytes,"format":format}));
        let response = r.route(success(), vec![]);
        if (seq, bytes, format) == (1, 4, "json") {
            assert!(response.is_ok());
            assert_eq!(done.try_recv().unwrap().unwrap(), b"null");
            assert!(r.route(success(), vec![]).is_err());
        } else {
            assert!(response.is_err());
            assert!(done.try_recv().is_err());
        }
    }
}

#[test]
fn virtual_vault_rejects_unknown_slots_operations_and_duplicate_ids() {
    let mut r = Router::default();
    let vault = |request, op: &str, slot: &str| {
        let mut h = head(request, "vault", 0, json!({"slot":slot}));
        h.operation = op.into();
        h
    };
    for (seq, op, slot) in [
        (1, "configured", "deepseek"),
        (VAULT_START, "get", "soe"),
        (VAULT_START, "configured", "invalid"),
    ] {
        assert!(r.vault(vault(seq, op, slot)).is_err());
    }
    assert!(r.control.is_empty());
    let (mut result, request) = r.vault(vault(VAULT_START, "configured", "soe")).unwrap();
    result.data = Vault::sandbox().execute(request);
    r.push(&result).unwrap();
    let (_, block) = r.control.pop_front().unwrap();
    let (h, _) = Header::read(&mut &block[..], "run").unwrap();
    assert_eq!(h.kind, "vault_result");
    assert_eq!(h.data, json!({"value":true}));
    assert!(r.vault(vault(VAULT_START, "configured", "soe")).is_err());
}

#[test]
fn disconnected_vault_queue_cannot_replace_credentials() {
    let pipes = Arc::new(Pipes::default());
    let shared = SandboxVault::default();
    let guard = shared.0.lock().unwrap();
    let (executed, done) = mpsc::channel();
    let tx = pipes.vault_worker(shared.clone(), move |entries, job| {
        executed.send(()).unwrap();
        entries.execute(job)
    });
    let mut h = head(
        VAULT_START,
        "vault",
        0,
        json!({"slot":"deepseek","value":"mock-new"}),
    );
    h.operation = "write".into();
    let job = pipes.router.lock().unwrap().vault(h).unwrap();
    assert!(tx.send(job).is_ok());
    pipes.close();
    drop(guard);
    assert_eq!(
        done.recv_timeout(Duration::from_secs(3)),
        Err(mpsc::RecvTimeoutError::Disconnected)
    );
    let get = Request::parse("read", json!({"slot":"deepseek"})).unwrap();
    assert_eq!(
        shared.0.lock().unwrap().execute(get),
        json!({"value":"mock-key"})
    );
}

#[test]
fn waiting_for_vault_does_not_block_command_responses() {
    let pipes = Arc::new(Pipes::default());
    let (started, waiting) = mpsc::channel();
    let (release, pause) = mpsc::channel();
    let tx = pipes.vault_worker(SandboxVault::default(), move |entries, request| {
        started.send(()).unwrap();
        pause.recv_timeout(Duration::from_secs(3)).unwrap();
        entries.execute(request)
    });
    let mut h = head(VAULT_START, "vault", 0, json!({"slot":"deepseek"}));
    h.operation = "configured".into();
    let job = pipes.router.lock().unwrap().vault(h).unwrap();
    assert!(tx.send(job).is_ok());
    waiting.recv_timeout(Duration::from_secs(3)).unwrap();
    let mut router = pipes.router.lock().unwrap();
    let mut answer = router.start(request("hi"), &[], None).unwrap();
    router.control.pop_front();
    router
        .route(head(1, "chunk", 0, json!({})), b"null".to_vec())
        .unwrap();
    let terminal = head(1, "success", 1, json!({"bytes":4,"format":"json"}));
    router.route(terminal, vec![]).unwrap();
    assert_eq!(answer.try_recv().unwrap().unwrap(), b"null");
    assert!(router.control.is_empty());
    release.send(()).unwrap();
    let (mut router, _) = pipes
        .ready
        .wait_timeout_while(router, Duration::from_secs(3), |router| {
            router.control.is_empty()
        })
        .unwrap();
    let (_, bytes) = router.control.pop_front().unwrap();
    let (result, _) = Header::read(&mut &bytes[..], "run").unwrap();
    assert_eq!(result.request, VAULT_START);
    assert_eq!(result.data, json!({"value":true}));
}

#[test]
fn timeout_retires_the_generation_and_releases_other_waiters() {
    let pipe = Transport {
        generation: "one".into(),
        pipes: Arc::default(),
    };
    tauri::async_runtime::block_on(async {
        let (a, b) = tokio::join!(
            pipe.call(
                "snapshot",
                json!({}),
                vec![],
                None,
                Duration::from_millis(20)
            ),
            pipe.call(
                "add",
                json!({"text":"input"}),
                vec![],
                None,
                Duration::from_secs(3)
            )
        );
        assert_eq!(a, Err(TIMEOUT));
        assert_eq!(b, Err(OFFLINE));
        assert!(pipe.closed());
    });
}
