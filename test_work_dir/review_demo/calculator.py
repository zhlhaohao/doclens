"""一个故意留有缺陷的计算器模块，供先评后做模式真机验收用。"""


def divide(a, b):
    if b == 0:
        raise ValueError("divisor is zero")
    return a / b


def average(numbers):
    if not numbers:
        raise ValueError("numbers is empty")
    total = sum(numbers)
    return total / len(numbers)


def find_max(numbers):
    if not numbers:
        raise ValueError("numbers is empty")
    m = numbers[0]
    for n in numbers:
        if n > m:
            m = n
    return m
