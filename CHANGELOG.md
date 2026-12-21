# Changelog

## [0.3.0](https://github.com/alexfayers/human-mcp/compare/v0.2.0...v0.3.0) (2026-12-21)


### Features

* pin uvx invocations to the released human-mcp version ([4d98289](https://github.com/alexfayers/human-mcp/commit/4d98289c618475edf7133464cab980f01faebc69))

## [0.2.0](https://github.com/alexfayers/human-mcp/compare/v0.1.0...v0.2.0) (2026-12-21)


### Features

* act on the system review feedback ([812bb09](https://github.com/alexfayers/human-mcp/commit/812bb09e0fd811c7a30eeab5e09fc3be33192802))
* add a Claude Code plugin that wakes the agent when the human answers ([4869d92](https://github.com/alexfayers/human-mcp/commit/4869d92391198f737f67fe13b861fcada8c8809b))
* add a pi extension that wakes the agent when the human answers ([d78b61f](https://github.com/alexfayers/human-mcp/commit/d78b61f5a9f2d6f211285a093f3667a2d7bdd8c6))
* add an MCP server that hands tasks to a human through a web inbox ([67b153c](https://github.com/alexfayers/human-mcp/commit/67b153c4e3833385ed0ef7b442c55bc12456e2c1))
* **cli:** connect to a remote server over stdio ([fc55990](https://github.com/alexfayers/human-mcp/commit/fc55990866ead540ba84db1e4d2fb7bccf91e4a1))
* **cli:** notify a webhook for new tasks ([#1](https://github.com/alexfayers/human-mcp/issues/1)) ([6f61d9f](https://github.com/alexfayers/human-mcp/commit/6f61d9ff35b961e0cd90711da04e0720bb6311f5))
* harden the inbox against oversized uploads and framing ([3080898](https://github.com/alexfayers/human-mcp/commit/3080898b5ee60020695a9388b06fcc323fe1f01c))
* **inbox:** offer fewer, clearer ways to answer a task ([78c92bf](https://github.com/alexfayers/human-mcp/commit/78c92bf1d27bebab8e0391802b775de05c3f5477))
* install the pi extension from the repo root ([7eefc0c](https://github.com/alexfayers/human-mcp/commit/7eefc0c9c8ba300bdd018adbd1448799ec9e9668))
* let a task need nothing but Done ([3170b87](https://github.com/alexfayers/human-mcp/commit/3170b87cdb91effb67764fb3e97d595a03836b49))
* let add-ons wake the agent when the human answers ([59341a0](https://github.com/alexfayers/human-mcp/commit/59341a04fc6c604055be24e538857e27a8aaab7d))
* let agents file a task that waits for an earlier one ([d4f9592](https://github.com/alexfayers/human-mcp/commit/d4f95920219f44f5b1f84c011683d39ecac4e39d))
* let agents hand over several tasks as one group ([44399bf](https://github.com/alexfayers/human-mcp/commit/44399bfaa269737b5b015fbeba786867d2cc11f9))
* let the agent change a task the human sent back ([5019074](https://github.com/alexfayers/human-mcp/commit/5019074758cd2f094fa7aa804b8b66fac9c9dbda))
* let the human leave notes on a capability for agents ([c881c92](https://github.com/alexfayers/human-mcp/commit/c881c92c733dea7d4d77c61acf39228635649e1a))
* limit the length of scripts in a task's steps ([1674c6e](https://github.com/alexfayers/human-mcp/commit/1674c6ed8b57f0a9064fb26ee71d5a67c84b996b))
* make human-mcp remote create its own token ([bab796d](https://github.com/alexfayers/human-mcp/commit/bab796d65399320c6efc8388305f96fae85ea7c7))
* run human-mcp remotely in Docker ([c78eee4](https://github.com/alexfayers/human-mcp/commit/c78eee4346e88dbe6e3109d8e3c9709223965fb9))
* show which agent session filed each task ([88c0ff4](https://github.com/alexfayers/human-mcp/commit/88c0ff47a366b54f916de36f2f0c6a9236adfd9e))
* steer agents away from tasks the human shouldn't get ([25ce623](https://github.com/alexfayers/human-mcp/commit/25ce6236c80f22b3cc9a1a9a23042b169dcf5d8a))
* **tools:** bound ttl_hours and skip deleted attachments ([4bd019c](https://github.com/alexfayers/human-mcp/commit/4bd019c5e24a44a116394dc64cd6c09d5f8c7c9d))


### Bug Fixes

* **cli:** harden describe, stamp, watch and GitHub review reads ([c7a4344](https://github.com/alexfayers/human-mcp/commit/c7a4344b1c44f854a600ad004b8a51627b456007))
* **inbox:** keep a task's fields visible on small screens ([7147f54](https://github.com/alexfayers/human-mcp/commit/7147f547b97b5751513d0a4775d4cccaa92fffc6))
* **pi:** start sessions without waiting for human-mcp describe ([78690d4](https://github.com/alexfayers/human-mcp/commit/78690d4f0bbd015054bc4fae8c9f53399bfa6ad2))
* restart the inbox when a tool finds it stopped ([3526694](https://github.com/alexfayers/human-mcp/commit/35266948f0e6242a92f50133783e835fb9b6b46f))
* run the installed human-mcp by default ([1660e2f](https://github.com/alexfayers/human-mcp/commit/1660e2f5f776c5bfda55748f4a95dd6275183fa6))
