import { useEffect, useRef, useState } from 'react'

/** One-slide-at-a-time viewer for carousel posts: swipe / scroll, arrows, dots, keyboard. */
export default function SlideCarousel({ urls }: { urls: string[] }) {
  const track = useRef<HTMLDivElement>(null)
  const [idx, setIdx] = useState(0)

  const go = (i: number) => {
    const el = track.current
    if (!el) return
    const n = Math.max(0, Math.min(urls.length - 1, i))
    el.scrollTo({ left: n * el.clientWidth, behavior: 'smooth' })
  }

  useEffect(() => {
    const el = track.current
    if (!el) return
    const onScroll = () => setIdx(Math.round(el.scrollLeft / el.clientWidth))
    el.addEventListener('scroll', onScroll, { passive: true })
    return () => el.removeEventListener('scroll', onScroll)
  }, [])

  const arrow =
    'absolute top-1/2 -translate-y-1/2 flex h-9 w-9 items-center justify-center rounded-full bg-white/90 text-lg font-bold text-gray-800 shadow ring-1 ring-gray-200 hover:bg-white disabled:opacity-0'

  return (
    <div className="w-full max-w-[360px]">
      <div
        className="relative"
        tabIndex={0}
        onKeyDown={(e) => {
          if (e.key === 'ArrowRight') go(idx + 1)
          if (e.key === 'ArrowLeft') go(idx - 1)
        }}
      >
        <div
          ref={track}
          className="flex snap-x snap-mandatory overflow-x-auto rounded-md bg-gray-100 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
        >
          {urls.map((url, i) => (
            <img
              key={url}
              src={url}
              alt={`Slide ${i + 1}`}
              draggable={false}
              className="aspect-[4/5] w-full flex-none snap-center object-contain"
            />
          ))}
        </div>
        <span className="absolute right-2 top-2 rounded-full bg-black/70 px-2 py-0.5 text-xs font-semibold text-white">
          {idx + 1}/{urls.length}
        </span>
        <button type="button" aria-label="Previous slide" className={`${arrow} left-2`} disabled={idx === 0} onClick={() => go(idx - 1)}>
          ‹
        </button>
        <button
          type="button"
          aria-label="Next slide"
          className={`${arrow} right-2`}
          disabled={idx === urls.length - 1}
          onClick={() => go(idx + 1)}
        >
          ›
        </button>
      </div>
      <div className="mt-2 flex justify-center gap-1.5">
        {urls.map((url, i) => (
          <button
            key={url}
            type="button"
            aria-label={`Go to slide ${i + 1}`}
            onClick={() => go(i)}
            className={`h-2 rounded-full transition-all ${i === idx ? 'w-5 bg-indigo-600' : 'w-2 bg-gray-300'}`}
          />
        ))}
      </div>
      <p className="mt-1 text-center text-xs text-gray-500">Carousel: {urls.length} slides in one post</p>
    </div>
  )
}
