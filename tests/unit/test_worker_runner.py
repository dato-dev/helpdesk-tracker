"""Надзор за фоновыми циклами.

Требование к воркеру не «работать», а «не останавливаться»: недоступность
SMTP-сервера не должна прекращать контроль сроков SLA, а сигнал остановки от
оркестратора обязан отрабатываться сразу, а не по истечении паузы.
"""

from __future__ import annotations

import asyncio

import pytest

from app.core import metrics
from app.workers.runner import Loop, _sleep_or_stop, run_loop


def _counter(name: str, loop: str) -> float:
    """Текущее значение счётчика цикла."""
    return metrics.REGISTRY.get_sample_value(name, {"loop": loop}) or 0.0


async def test_loop_stops_on_signal() -> None:
    """Установленное событие останавливает цикл."""
    calls = 0

    async def step() -> int:
        nonlocal calls
        calls += 1
        if calls >= 3:
            stop.set()
        return 0

    stop = asyncio.Event()
    await run_loop(Loop("stop-test", 0.001, step), stop)
    assert calls == 3


async def test_error_does_not_stop_loop() -> None:
    """Отказ прохода считается и не прекращает работу цикла.

    Падение процесса целиком означало бы, что временная недоступность
    SMTP-сервера останавливает ещё и эскалацию сроков.
    """
    stop = asyncio.Event()
    attempts = 0
    before = _counter("helpdesk_worker_errors_total", "error-test")

    async def step() -> int:
        nonlocal attempts
        attempts += 1
        if attempts >= 3:
            stop.set()
            return 0
        raise RuntimeError("база недоступна")

    await run_loop(Loop("error-test", 0.001, step), stop)

    assert attempts == 3
    assert _counter("helpdesk_worker_errors_total", "error-test") == before + 2


async def test_successful_pass_updates_heartbeat() -> None:
    """Успешный проход обновляет отметку времени.

    Именно она отвечает на вопрос «воркер жив?»: счётчик проходов растёт и при
    цикле, падающем на каждой итерации, а эта метрика в такой ситуации замирает.
    """
    stop = asyncio.Event()

    async def step() -> int:
        stop.set()
        return 0

    await run_loop(Loop("beat-test", 0.001, step), stop)
    assert _counter("helpdesk_worker_last_success_timestamp", "beat-test") > 0


async def test_iterations_are_counted() -> None:
    """Число проходов попадает в метрику."""
    stop = asyncio.Event()
    passes = 0
    before = _counter("helpdesk_worker_iterations_total", "count-test")

    async def step() -> int:
        nonlocal passes
        passes += 1
        if passes >= 2:
            stop.set()
        return 0

    await run_loop(Loop("count-test", 0.001, step), stop)
    assert _counter("helpdesk_worker_iterations_total", "count-test") == before + 2


async def test_pending_work_skips_the_pause() -> None:
    """Пока очередь не пуста, цикл не засыпает на интервал.

    Иначе разбор накопившейся пачки растянулся бы на интервал за уведомление: при
    минутном интервале очередь из сотни писем расходилась бы полтора часа.
    """
    stop = asyncio.Event()
    passes = 0

    async def step() -> int:
        nonlocal passes
        passes += 1
        if passes >= 5:
            stop.set()
        # Ненулевой ответ означает «работа была»: следующий проход немедленно.
        return 1

    # Интервал заведомо больше отпущенного времени: если бы цикл его выдерживал,
    # пять проходов не уместились бы.
    async with asyncio.timeout(2):
        await run_loop(Loop("busy-test", 30.0, step), stop)
    assert passes == 5


@pytest.mark.parametrize("seconds", [0.0, 0.01])
async def test_sleep_reports_stop_signal(seconds: float) -> None:
    """Ожидание сообщает об остановке независимо от длительности паузы."""
    stop = asyncio.Event()
    stop.set()
    assert await _sleep_or_stop(stop, seconds) is True


async def test_sleep_times_out_without_signal() -> None:
    """Без сигнала пауза истекает и цикл продолжается."""
    assert await _sleep_or_stop(asyncio.Event(), 0.01) is False
