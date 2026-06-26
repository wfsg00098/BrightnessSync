# gamma_lookup_2_2.py
# Fixed integer lookup tables for gamma = 2.2.
#
# MASTER_TO_GAMMA[p]:
#   visible / linear master_percent 0..100 -> gammaed device_percent 0..100
#
# GAMMA_TO_MASTER[y]:
#   gammaed device_percent 0..100 -> nearest visible / linear master_percent 0..100
#
# Runtime does not calculate x ** 2.2. Both directions are fixed tables.

MASTER_TO_GAMMA = [0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 4, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 11, 11, 12, 13, 13, 14, 15, 16, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 33, 34, 35, 36, 37, 39, 40, 41, 43, 44, 46, 47, 49, 50, 52, 53, 55, 56, 58, 60, 61, 63, 65, 66, 68, 70, 72, 74, 75, 77, 79, 81, 83, 85, 87, 89, 91, 94, 96, 98, 100]

GAMMA_TO_MASTER = [0, 12, 17, 20, 23, 26, 28, 30, 32, 33, 35, 37, 38, 40, 41, 42, 43, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 60, 60, 61, 62, 63, 64, 64, 65, 66, 67, 67, 68, 69, 70, 70, 71, 72, 72, 73, 74, 74, 75, 76, 76, 77, 77, 78, 79, 79, 80, 80, 81, 82, 82, 83, 83, 84, 84, 85, 86, 86, 87, 87, 88, 88, 89, 89, 90, 90, 91, 91, 92, 92, 93, 93, 94, 94, 95, 95, 96, 96, 97, 97, 98, 98, 99, 99, 100, 100]


def clamp_percent(x):
    """Clamp a value to integer percent 0..100."""
    return max(0, min(100, int(round(float(x)))))


def master_to_gamma_percent(master_percent):
    """Map visible/linear master percent 0..100 to gammaed percent 0..100."""
    return MASTER_TO_GAMMA[clamp_percent(master_percent)]


def gamma_percent_to_master(gamma_percent):
    """Map gammaed percent 0..100 back to nearest visible/linear master percent 0..100."""
    return GAMMA_TO_MASTER[clamp_percent(gamma_percent)]


def gamma_percent_to_device_percent(gamma_percent, out_min=0, out_max=100):
    """Map gammaed 0..100 into a physical device range, e.g. Windows 20..85."""
    gamma_percent = clamp_percent(gamma_percent)
    out_min = int(out_min)
    out_max = int(out_max)
    if out_max < out_min:
        raise ValueError("out_max must be >= out_min")
    return int(round(out_min + gamma_percent * (out_max - out_min) / 100.0))


def device_percent_to_gamma_percent(device_percent, out_min=0, out_max=100):
    """Map a physical device range back to gammaed 0..100."""
    device_percent = int(round(float(device_percent)))
    out_min = int(out_min)
    out_max = int(out_max)
    if out_max == out_min:
        return 0
    normalized = (device_percent - out_min) * 100.0 / (out_max - out_min)
    return clamp_percent(normalized)


def master_to_device_percent(master_percent, out_min=0, out_max=100):
    """Map visible/linear master 0..100 directly to physical device value."""
    return gamma_percent_to_device_percent(
        master_to_gamma_percent(master_percent),
        out_min,
        out_max,
    )


def device_percent_to_master(device_percent, out_min=0, out_max=100):
    """Map physical device value back to visible/linear master 0..100."""
    return gamma_percent_to_master(
        device_percent_to_gamma_percent(device_percent, out_min, out_max)
    )
