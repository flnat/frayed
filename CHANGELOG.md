# Changelog

## [0.1.0-alpha.3](https://github.com/flnat/frayed/compare/v0.1.0-alpha.2...v0.1.0-alpha.3) (2026-12-31)


### Features

* compare the tasks of a thread pool with each other ([#20](https://github.com/flnat/frayed/issues/20)) ([a9570db](https://github.com/flnat/frayed/commit/a9570db0317cebc4461e680905d14d0954f465bb8642b94b70db57f2a87fda3f))


### Bug Fixes

* **core:** make tests with many threads finish in reasonable time ([2611699](https://github.com/flnat/frayed/commit/2611699b8834dcc651f9eb2f3e5680b4fd95c29020abecabbf38a87f42338dec))
* **core:** stop memory from growing with every thread and key of a test ([6b62de3](https://github.com/flnat/frayed/commit/6b62de3ff9914af5c8fbdcbd160b40547b9a1acad92b337e2600af6f23c39e0e))
* **sync:** see the locks of modules that were imported before frayed ([#17](https://github.com/flnat/frayed/issues/17)) ([2339797](https://github.com/flnat/frayed/commit/2339797d07e49e948517bab93e42d0baea92a75df9799bf6029972e60f4a90d3))

## [0.1.0-alpha.2](https://github.com/flnat/frayed/compare/v0.1.0-alpha.1...v0.1.0-alpha.2) (2026-12-30)


### Features

* recognise futures, events, conditions, semaphores, barriers and simple queues ([#11](https://github.com/flnat/frayed/issues/11)) ([887f788](https://github.com/flnat/frayed/commit/887f78884c472bb3781cfacfab24dcb2a9e94688728464b0dc9f2a8fced491ef))
* report races in test files and on global and nonlocal variables ([#10](https://github.com/flnat/frayed/issues/10)) ([e89de4f](https://github.com/flnat/frayed/commit/e89de4f7be42273af7ae356d6e88f3185d5901cd0ce66773f76849b05487907b))


### Bug Fixes

* keep a program behaving under frayed as it does without it ([#13](https://github.com/flnat/frayed/issues/13)) ([958388b](https://github.com/flnat/frayed/commit/958388be76aeb503eaa35d230d67436d30f758cf44070f683c5f3c70bac0652f))
* stop hangs and false alarms of the detector ([#7](https://github.com/flnat/frayed/issues/7)) ([f68cc75](https://github.com/flnat/frayed/commit/f68cc75cc7d5c020d444e99f6259d5b8bae16fa1103cf0d6d06d5d572217a0bf))
* stop hangs through finalizers that take a lock, and limit what a test keeps ([#16](https://github.com/flnat/frayed/issues/16)) ([22c1bf3](https://github.com/flnat/frayed/commit/22c1bf3b9abdbbef93f24525543dc3e9822d573b96d49440df20b2d9f5551f77))
* **sync:** make tracked locks and queues behave like the real ones ([#15](https://github.com/flnat/frayed/issues/15)) ([e4afc12](https://github.com/flnat/frayed/commit/e4afc12e38fca7253fb03e2778ac9fd0ab997b36d736a9c26037b5f83f95396a))

## [0.1.0-alpha.1](https://github.com/flnat/frayed/compare/v0.1.0-alpha.0...v0.1.0-alpha.1) (2026-12-28)


### Features

* report unlocked attribute updates with pytest --frayed ([#1](https://github.com/flnat/frayed/issues/1)) ([50d07d4](https://github.com/flnat/frayed/commit/50d07d4a7ab140d60d4dea6b9b92786d95e6bfab523d07e3a07e1f2f4e579b8e))
* report unsafe caches and split locks ([#4](https://github.com/flnat/frayed/issues/4)) ([b7ec6d0](https://github.com/flnat/frayed/commit/b7ec6d0043bba34413693818705c11611b79b414bf2109f748c7adc4cee4d6ee))
