from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED


def dispatch(pending, limit, execute, blocked):
    jobs = iter(pending)
    active = set()
    with ThreadPoolExecutor(max_workers=limit) as pool:
        while True:
            while len(active) < limit and not blocked():
                job = next(jobs, None)
                if job is None:
                    break
                active.add(pool.submit(execute, job))
            if not active:
                return
            done, active = wait(active, return_when=FIRST_COMPLETED)
            for future in done:
                future.result()
