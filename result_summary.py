import math


def calculate_overall_score(results):
    scores = []
    for result in results:
        score = result.get("score")
        if (
            result.get("error")
            or isinstance(score, bool)
            or not isinstance(score, (int, float))
            or not math.isfinite(score)
            or not 0 <= score <= 100
        ):
            continue
        scores.append(float(score))

    if not scores:
        return None, 0

    return round(sum(scores) / len(scores), 1), len(scores)


def pie_chart_label_positions(score):
    if (
        isinstance(score, bool)
        or not isinstance(score, (int, float))
        or not math.isfinite(score)
        or not 0 <= score <= 100
    ):
        return None

    def position(angle_degrees):
        angle = math.radians(angle_degrees)
        return {
            "left": round(50 + 30 * math.sin(angle), 1),
            "top": round(50 - 30 * math.cos(angle), 1),
        }

    return {
        "ai": position(float(score) * 1.8),
        "human": position(180 + float(score) * 1.8),
    }
