import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from math import ceil
from statistics import median
from threading import Barrier
from time import perf_counter


CONCURRENCY_LEVELS = (1, 10, 50, 100)
ROUTES = ("/restaurants", "/restaurants/1", "/restaurants/1/menu")


def run_trial(port: int, concurrency: int, requests_per_client: int):
    started = 0.0

    def start_timer():
        nonlocal started
        started = perf_counter()

    ready = Barrier(concurrency, action=start_timer)

    def run_client(client_number: int):
        latencies = []
        errors = Counter()
        with closing(HTTPConnection("127.0.0.1", port, timeout=10)) as connection:
            ready.wait(timeout=30)
            for request_number in range(requests_per_client):
                route = ROUTES[(client_number + request_number) % len(ROUTES)]
                request_start = perf_counter()
                try:
                    connection.request("GET", route)
                    response = connection.getresponse()
                    response.read()
                except (OSError, HTTPException) as error:
                    errors[type(error).__name__] += 1
                    connection.close()
                    continue
                if response.status == 200:
                    latencies.append((perf_counter() - request_start) * 1_000)
                else:
                    errors[str(response.status)] += 1
        return latencies, errors

    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        clients = list(executor.map(run_client, range(concurrency)))
        elapsed = perf_counter() - started

    latencies = []
    errors = Counter()
    for client_latencies, client_errors in clients:
        latencies.extend(client_latencies)
        errors.update(client_errors)
    return elapsed, latencies, errors


def print_metrics(label, elapsed, latencies, errors):
    successes = len(latencies)
    failures = errors.total()
    error_rate = 100 * failures / (successes + failures)
    if successes:
        p95 = sorted(latencies)[ceil(0.95 * successes) - 1]
        latency_summary = f"median {median(latencies):.2f} ms, p95 {p95:.2f} ms"
    else:
        latency_summary = "no successful latencies"
    print(
        f"{label}: {successes + failures} attempts in {elapsed:.3f} s, "
        f"{successes / elapsed:.2f} successful req/s, {latency_summary}, "
        f"errors {failures} ({error_rate:.2f}%) {dict(errors)}",
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser(description="Benchmark Dispatch's seeded GET routes over local HTTP")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    for concurrency in CONCURRENCY_LEVELS:
        requests_per_client = max(30, ceil(600 / concurrency))
        warmup = run_trial(args.port, concurrency, 12)
        print_metrics(f"c={concurrency} warm-up", *warmup)

        seconds = 0.0
        latencies = []
        errors = Counter()
        for run in range(1, 4):
            elapsed, run_latencies, run_errors = run_trial(args.port, concurrency, requests_per_client)
            print_metrics(f"c={concurrency} run {run}", elapsed, run_latencies, run_errors)
            seconds += elapsed
            latencies.extend(run_latencies)
            errors.update(run_errors)
        print_metrics(f"c={concurrency} combined", seconds, latencies, errors)


if __name__ == "__main__":
    main()
