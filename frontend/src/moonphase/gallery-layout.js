// The responsive layout contract is shared, not tied to a route.
export const GALLERY_COMPACT_MAX=720;
export const GALLERY_COMPACT_MEDIA=`(max-width:${GALLERY_COMPACT_MAX}px)`;
const blend=(value,low,high)=>Math.max(0,Math.min(1,(value-low)/(high-low)));
export const galleryLayoutFactors=width=>({
 compact:blend(width,393,GALLERY_COMPACT_MAX),
 middle:blend(width,GALLERY_COMPACT_MAX+1,840),
});
// Align the visible lunar margins and action text with the nav baseline.
export function balancedGalleryAction({viewportHeight,navBottom,moonTop,moonBottom,actionTop,actionHeight,inset,textInset}) {
 const baseTop=actionTop-inset;
 return Math.max(0,Math.min(moonTop+moonBottom-navBottom-baseTop-textInset,viewportHeight-baseTop-actionHeight-4));
}

// Place the lunar action one third of the usable space after the visible edge.
export const lunarActionOffset=(edge,end,height)=>Math.max(0,end-edge-height)*.33;
