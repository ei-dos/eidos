// The responsive layout contract is shared, not tied to a route.
export const GALLERY_COMPACT_MAX=720;
export const GALLERY_COMPACT_MEDIA=`(max-width:${GALLERY_COMPACT_MAX}px)`;
const blend=(value,low,high)=>Math.max(0,Math.min(1,(value-low)/(high-low)));
export const galleryLayoutFactors=width=>({
 compact:blend(width,393,GALLERY_COMPACT_MAX),
 middle:blend(width,GALLERY_COMPACT_MAX+1,840),
});
