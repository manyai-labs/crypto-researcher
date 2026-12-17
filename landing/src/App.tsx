import { MotionConfig } from 'framer-motion';
import { useShowcaseData } from './data/showcaseData';
import { Navbar } from './components/Navbar';
import { HeroSection } from './components/HeroSection';
import { PipelineExplorer } from './components/PipelineExplorer';
import { BlindCourtLab } from './components/BlindCourtLab';
import { ContagionStressLab } from './components/ContagionStressLab';
import { WatchdogRatchetSection } from './components/WatchdogRatchetSection';
import { SecurityBoundary } from './components/SecurityBoundary';
import { VaultUniverseExplorer } from './components/VaultUniverseExplorer';
import { FooterCta } from './components/FooterCta';

export default function App() {
  const { data, isLive } = useShowcaseData();

  return (
    <MotionConfig reducedMotion="user">
      <div className="min-h-screen bg-[#06080d] text-[#eef1f6]">
        <Navbar data={data} isLive={isLive} />
        <main>
          <HeroSection data={data} isLive={isLive} />
          <PipelineExplorer data={data} />
          <BlindCourtLab data={data} isLive={isLive} />
          <ContagionStressLab data={data} isLive={isLive} />
          <WatchdogRatchetSection data={data} isLive={isLive} />
          <SecurityBoundary data={data} />
          <VaultUniverseExplorer data={data} isLive={isLive} />
        </main>
        <FooterCta data={data} />
      </div>
    </MotionConfig>
  );
}
