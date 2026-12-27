import { describe, expect, it } from 'vitest'
import { candidates, imageRoot, musePicture, relativeImage } from './imagePaths'

describe('relative post image resolution',()=>{
  const muse = 'workspace/imagine_media/media-generation-sketch-0-12345678-1234-1234-abcd-123456789abc.webp'
  const root = imageRoot('workspace/imagine_media/', 'D:\\作品', 'muse')!
  it('keeps original filenames for older Muse posts',()=>{
    expect(musePicture(muse)).toBe(muse)
    expect(musePicture('workspace/imagine_media/private.webp')).toBe('')
    expect(candidates(muse,'muse',[root])).toEqual(['D:\\作品\\'+muse.split('/')[2]])
    expect(candidates(muse,'other',[root])).toEqual([])
  })
  it('uses the most specific author mapping and leaves conflicts selectable',()=>{
    const shared=imageRoot('', 'C:\\shared', '')!
    const other=imageRoot(root.prefix, 'E:\\art', 'muse')!
    expect(candidates(muse,'muse',[shared,root,other,root])).toHaveLength(2)
    expect(candidates('./images/a.png','x',[shared])).toEqual(['C:\\shared\\images\\a.png'])
    expect(candidates('a.png','x',[shared])).toEqual(['C:\\shared\\a.png'])
  })
  it('rejects traversal, device names, absolute and network paths',()=>{
    for(const name of ['../a.webp','dir/../a.webp','C:/a.png','//server/a.jpg','dir/NUL.jpg','dir/file:part.png','dir/./a.png','https://example.org/x.webp']){
      expect(relativeImage(name)).toBeNull()
    }
  })
})
