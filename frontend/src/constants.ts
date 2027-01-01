// Links the studio shows in the UI, in one place so the Colab quick start
// cannot drift between Setup, Create and the README. A stale branch name here
// sends every user to a build from months ago — which is exactly what had
// happened (the README, Create and Setup each pinned an old agent branch).
export const GITHUB_REPO = "https://github.com/iammeandmealone/wangp";

/** Released branch the notebook and the bundle docs point at. */
export const GITHUB_BRANCH = "main";

/** The notebook on GitHub (what the docs link to). */
export const NOTEBOOK_GITHUB_URL =
  `${GITHUB_REPO}/blob/${GITHUB_BRANCH}/colab/WanGP_Colab.ipynb`;

/** "Open in Colab" — one click from Setup/Create. */
export const COLAB_NOTEBOOK_URL =
  `https://colab.research.google.com/github/iammeandmealone/wangp/blob/${GITHUB_BRANCH}/colab/WanGP_Colab.ipynb`;
