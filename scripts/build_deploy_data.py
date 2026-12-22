"""Generate the small datasets baked into the backend image.

The image needs a baseline population (for the playground's campaign
generator) and a small combined training set (for the retrain worker). Both
are gitignored, so CI and `make deploy` build them with this script before
`docker build`. Deterministic (fixed seeds), and fast: 2,000 consumers and
2 campaigns per attack family.
"""

from collections import defaultdict

import stage5.training.generate_training_data as gtd
from src.dataset.stage2 import build_stage2_dataset
from src.generators.dataset import generate_stage1_dataset
from stage5.config.settings import STAGE5_DATA_DIR

N_CONSUMERS = 2000
N_MERCHANTS = 100


def main() -> None:
    baseline_s1 = STAGE5_DATA_DIR / "baseline" / "stage1"
    baseline_s2 = STAGE5_DATA_DIR / "baseline" / "stage2"
    generate_stage1_dataset(
        seed=42, output_dir=baseline_s1, n_consumers=N_CONSUMERS, n_merchants=N_MERCHANTS
    )
    build_stage2_dataset(input_dir=baseline_s1, output_dir=baseline_s2, clean=True)

    # Reuse the baseline just generated -- gtd.main() detects the matching
    # cache manifest and skips regenerating it. Capped to 2 campaigns per
    # family (32 scenarios): the deployed retrain path only needs a small
    # real dataset, not the full 1,280.
    gtd.STAGE5_N_CONSUMERS = N_CONSUMERS
    gtd.STAGE5_N_MERCHANTS = N_MERCHANTS
    by_family = defaultdict(list)
    for sc in gtd.ATTACK_SCENARIOS:
        by_family[sc["attack_id"]].append(sc)
    gtd.ATTACK_SCENARIOS = [sc for fam in by_family.values() for sc in fam[:2]]
    gtd.main()


if __name__ == "__main__":
    main()
